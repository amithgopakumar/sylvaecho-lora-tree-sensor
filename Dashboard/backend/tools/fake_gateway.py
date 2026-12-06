"""
A stand-in for the LoRa gateway: sends sample tree reports over MQTT exactly as the real
gateway does, so the whole path broker -> server -> dashboard can be tested before any
node is built.

It logs in as a registered gateway: user name gw-<12 hex digits of the MAC>, the password
the dashboard showed when the gateway was registered, and topics
sylvaecho/gw-<mac>/<node>/<type> (reports) and sylvaecho/gw-<mac>/status (online/offline).
Each report is signed with the tree's key, like a real node.

  Sample data for a registered test tree, to the cloud server:
    .venv/bin/python tools/fake_gateway.py --host ai.aegisnex.in --port 8883 --tls \\
        --mac 74:4d:bd:95:b4:68 --password <gateway password> --tree 1:<tree key> --count 20

  Local broker, the three simulated trees of a DEMO=1 server:
    .venv/bin/python tools/fake_gateway.py --host localhost --mac 02:00:00:00:00:01 --password <...>

    .venv/bin/python tools/fake_gateway.py --print-demo-keys

Never use the demo keys on real nodes.
"""
import argparse
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DB_PATH"] = ":memory:"  # importing app must not touch the real database (also inside the server container)

p = argparse.ArgumentParser(description="Send sample SylvaEcho reports as a registered gateway.")
p.add_argument("--host", default="localhost", help="MQTT broker (the cloud server's domain)")
p.add_argument("--port", type=int, default=1883, help="1883 local broker, 8883 cloud (with --tls)")
p.add_argument("--tls", action="store_true", help="encrypted MQTT (cloud broker, port 8883)")
p.add_argument("--ca", default="", help="CA file for --tls (default: the system's CAs)")
p.add_argument("--mac", default="", help="the gateway's Wi-Fi MAC, as registered in the dashboard")
p.add_argument("--password", default="", help="the gateway's MQTT password from the dashboard")
p.add_argument("--tree", action="append", default=[], metavar="NODE:KEY",
               help="a registered tree and its 64-hex-digit key (repeat for more); default: the demo trees")
p.add_argument("--every", type=float, default=5.0, help="seconds between rounds of reports")
p.add_argument("--count", type=int, default=0, help="stop after this many rounds (0: run until Ctrl-C)")
p.add_argument("--chainsaw", action="store_true", help="make the last report of the first tree a chainsaw alert")
p.add_argument("--print-demo-keys", action="store_true")
a = p.parse_args()

import app  # noqa: E402  (the simulator and packet format live in the server)
import mqtt_logins  # noqa: E402

if a.print_demo_keys:
    print(json.dumps({str(n): app.demo_key(n).hex() for n in app.NODE_NAMES}, indent=2))
    raise SystemExit(0)

if not a.mac:
    p.error("--mac is required: the gateway's MAC address as registered in the dashboard")
try:
    gw = mqtt_logins.gateway_id(a.mac)
except ValueError as e:
    p.error(str(e))

keys: dict[int, bytes] = {}
for t in a.tree:
    try:
        node, hexkey = t.split(":", 1)
        keys[int(node)] = bytes.fromhex(hexkey.strip())
        assert len(keys[int(node)]) == 32
    except (ValueError, AssertionError):
        p.error(f"--tree {t!r}: expected NODE:KEY with a 64-hex-digit key")
if not keys:
    keys = {n: app.demo_key(n) for n in app.NODE_NAMES}

import paho.mqtt.client as mqtt  # noqa: E402

connected = threading.Event()
refused: list[str] = []


def on_connect(_c, _u, _flags, reason, _props=None):
    if reason.is_failure:
        refused.append(str(reason))
    connected.set()


c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=gw)
c.username_pw_set(gw, a.password)
if a.tls:
    ca = a.ca or None
    if ca is None:
        try:
            import certifi  # the system's CAs are not always set up for Python on macOS
            ca = certifi.where()
        except ImportError:
            pass
    c.tls_set(ca_certs=ca)
c.on_connect = on_connect
c.will_set(f"sylvaecho/{gw}/status", "offline", qos=1, retain=True)
try:
    c.connect(a.host, a.port, keepalive=60)
except OSError as e:
    raise SystemExit(f"cannot reach {a.host}:{a.port}: {e}")
c.loop_start()
if not connected.wait(15) or refused:
    raise SystemExit(f"broker refused {gw}: {refused[0] if refused else 'no answer'}. "
                     "Check --mac and --password (register the gateway in the dashboard first).")
c.publish(f"sylvaecho/{gw}/status", "online", qos=1, retain=True).wait_for_publish(5)
sim = app.Sim(keys)
print(f"fake gateway {gw}: {a.host}:{a.port}{' (TLS)' if a.tls else ''}, trees {sorted(keys)}, Ctrl-C to stop")
rounds = 0
try:
    while True:
        rounds += 1
        last = a.count and rounds == a.count
        for i, n in enumerate(keys):
            kind = "logging_alert" if a.chainsaw and last and i == 0 else "report"
            rep = sim.signed(sim.report(n, time.time(), kind))
            msg = {k: rep[k] for k in ("node", "seq", "type", "rssi", "snr")} | {"raw": rep["raw"]}
            c.publish(f"sylvaecho/{gw}/{n}/{rep['type']}", json.dumps(msg), qos=1).wait_for_publish(5)
            sc1 = rep["sc1"]
            print(f"  node {n} seq {rep['seq']:5d} {rep['type']:13s} {rep['temp_c']:5.1f} C  soil {sc1['soil_pct']}%  "
                  f"battery {sc1['soc']}%  -> sylvaecho/{gw}/{n}/{rep['type']}")
        if last:
            break
        time.sleep(a.every)
except KeyboardInterrupt:
    pass
c.publish(f"sylvaecho/{gw}/status", "offline", qos=1, retain=True).wait_for_publish(5)
c.disconnect()
print(f"sent {rounds} round(s)")
