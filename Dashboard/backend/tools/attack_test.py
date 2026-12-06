"""
Attack test for the EP5C video: replay, forge and strip a real signed packet,
publish each one over MQTT the way an attacker with broker access would, and
show the server rejecting every one (read back from /api/security).

    .venv/bin/python tools/attack_test.py --node 1 [--url http://localhost:8000] [--password ...]
                                          --mqtt-user gw-<mac> --mqtt-pass ... [--mqtt-host localhost --mqtt-port 1883 --tls --ca ca.pem]

The attacker is given a registered gateway's broker login (the worst case: a stolen gateway),
and publishes under that gateway's topic, sylvaecho/<gw>/<node>/report.

It takes the node's last accepted packet (what an attacker could record over the
air) and publishes:
  1. the same packet again                 -> replay
  2. the packet with one byte changed      -> bad_tag   (forged chainsaw alert)
  3. the packet with the signature removed -> unsigned
"""
import argparse
import json
import time
import urllib.error
import urllib.request

import paho.mqtt.client as mqtt

p = argparse.ArgumentParser()
p.add_argument("--node", type=int, default=1)
p.add_argument("--url", default="http://localhost:8000")
p.add_argument("--password", default="")
p.add_argument("--mqtt-host", default="localhost")
p.add_argument("--mqtt-port", type=int, default=1883)
p.add_argument("--mqtt-user", required=True, help="a registered gateway's login, gw-<mac>")
p.add_argument("--mqtt-pass", default="")
p.add_argument("--tls", action="store_true")
p.add_argument("--ca", default="", help="CA file for --tls (default: system CAs)")
a = p.parse_args()


def call(method, path, body=None, token=""):
    req = urllib.request.Request(a.url + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("content-type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


session = ""
if a.password:
    code, body = call("POST", "/api/login", {"password": a.password})
    session = body.get("token", "")
code, pkt = call("GET", f"/api/nodes/{a.node}/last-packet", token=session)
if code != 200:
    raise SystemExit(f"no captured packet for node {a.node}: {code} {pkt}")
raw = bytes.fromhex(pkt["raw"])
print(f"captured packet from node {a.node}: {len(raw)} bytes")
# The server ignores the same packet heard twice within 10 s (two gateways), so wait
# like a real attacker would before replaying it.
print("waiting 12 s before replaying ...")
time.sleep(12)

forged = bytearray(raw)
forged[0] = 0x02        # type -> logging_alert
forged[6] = 99          # saw score 99
stripped = bytearray(raw[:-16])
stripped[18] &= ~0x02

tests = [
    ("replay the same packet", raw, "replay"),
    ("forge a chainsaw alert (2 bytes changed)", bytes(forged), "bad_tag"),
    ("strip the signature", bytes(stripped), "unsigned"),
]
c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=a.mqtt_user)
c.username_pw_set(a.mqtt_user, a.mqtt_pass)
if a.tls:
    ca = a.ca or None
    if ca is None:
        try:
            import certifi  # the system's CAs are not always set up for Python on macOS
            ca = certifi.where()
        except ImportError:
            pass
    c.tls_set(ca_certs=ca)
c.connect(a.mqtt_host, a.mqtt_port)
c.loop_start()
ok = True
for name, data, want in tests:
    _, before = call("GET", "/api/security?limit=50", token=session)
    seen = {(e.get("ts"), e.get("reason")) for e in before.get("events", before if isinstance(before, list) else [])}
    c.publish(f"sylvaecho/{a.mqtt_user}/{a.node}/report", json.dumps({"node": a.node, "raw": data.hex(), "rssi": -95, "snr": 4.0}), qos=1).wait_for_publish(5)
    got = None
    for _ in range(30):
        time.sleep(0.2)
        _, after = call("GET", "/api/security?limit=50", token=session)
        new = [e for e in after.get("events", after if isinstance(after, list) else []) if (e.get("ts"), e.get("reason")) not in seen]
        if new:
            got = new[0].get("reason"); break
    good = got == want
    ok &= good
    print(f"  {'PASS' if good else 'FAIL'}  {name:42s} -> rejected: {got}")
c.loop_stop()
print("all attacks rejected" if ok else "SOME ATTACKS WERE NOT REJECTED")
raise SystemExit(0 if ok else 1)
