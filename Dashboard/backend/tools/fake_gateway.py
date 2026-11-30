"""
A stand-in for the LoRa gateway: publishes simulated, signed tree reports over
MQTT exactly as the real gateway does (topic sylvaecho/<node>/<type>, JSON with
the raw packet), so the whole path broker -> server -> dashboard can be tested
before any node is built.

    .venv/bin/python tools/fake_gateway.py --host localhost [--port 1883] [--user gw --password ...]
                                           [--tls --ca ca.pem] [--every 5]
    .venv/bin/python tools/fake_gateway.py --print-demo-keys > /tmp/demo_keys.json

The packets are signed with the simulator's public demo keys. Start the server
with KEYS_PATH pointing at the file from --print-demo-keys (or with DEMO=1) so
it can check them. Never use the demo keys on real nodes.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DB_PATH", ":memory:")  # importing app must not touch the real database

p = argparse.ArgumentParser()
p.add_argument("--host", default="localhost")
p.add_argument("--port", type=int, default=1883)
p.add_argument("--user", default="")
p.add_argument("--password", default="")
p.add_argument("--tls", action="store_true", help="encrypted MQTT (cloud broker, port 8883)")
p.add_argument("--ca", default="", help="CA file for --tls (default: system CAs)")
p.add_argument("--every", type=float, default=5.0, help="seconds between rounds of reports")
p.add_argument("--print-demo-keys", action="store_true")
a = p.parse_args()

import app  # noqa: E402  (the simulator and packet format live in the server)

if a.print_demo_keys:
    print(json.dumps({str(n): app.demo_key(n).hex() for n in app.NODE_NAMES}, indent=2))
    raise SystemExit(0)

import paho.mqtt.client as mqtt  # noqa: E402

c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="sylvaecho-gw-fake")
if a.user:
    c.username_pw_set(a.user, a.password)
if a.tls:
    c.tls_set(ca_certs=a.ca or None)
c.will_set("sylvaecho/gateway/status", "offline", qos=1, retain=True)
c.connect(a.host, a.port)
c.loop_start()
c.publish("sylvaecho/gateway/status", "online", qos=1, retain=True)
sim = app.Sim()
print(f"fake gateway: publishing to {a.host}:{a.port}{' (TLS)' if a.tls else ''}, Ctrl-C to stop")
try:
    while True:
        for n in app.NODE_NAMES:
            rep = sim.signed(sim.report(n, time.time()))
            rep.pop("demo", None)  # a gateway does not know it is a demo
            msg = {k: rep[k] for k in ("node", "seq", "type", "rssi", "snr")} | {"raw": rep["raw"]}
            c.publish(f"sylvaecho/{n}/{rep['type']}", json.dumps(msg), qos=1).wait_for_publish(5)
            print(f"  node {n} seq {rep['seq']} -> sylvaecho/{n}/{rep['type']}")
        time.sleep(a.every)
except KeyboardInterrupt:
    c.publish("sylvaecho/gateway/status", "offline", qos=1, retain=True).wait_for_publish(5)
