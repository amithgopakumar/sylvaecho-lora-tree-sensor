"""
SylvaEcho dashboard backend (FastAPI + SQLite).

Reports arrive one way: MQTT. Each gateway publishes the decoded packet as JSON
(Gateway_zephyr/src/decode.cpp, report_to_json) to sylvaecho/<gateway>/<node>/<type>
on a broker, and this server subscribes to sylvaecho/# (set MQTT_HOST).
  - Local test:  a broker on the same PC, MQTT_HOST=localhost
  - Cloud:       the broker on the server (Dashboard/deploy). Gateways connect to it
                 over TLS on port 8883 with their own user name and password; this
                 server connects on localhost with MQTT_USER / MQTT_PASS.
  - DEMO=1       built-in simulator, marked "demo": true (no broker needed);
                 tools/fake_gateway.py publishes the same simulated packets over MQTT.

Security
  - Registered gateways (MAC identity, mqtt_logins.py): a gateway logs in to the
    broker as gw-<its Wi-Fi MAC> with a password issued here, and the broker lets it
    publish only under sylvaecho/gw-<its MAC>/. This server accepts reports only
    from gateways registered and active in the dashboard, and writes the broker's
    password file from that list (MQTT_PASSWD_FILE).
  - Registered trees: only nodes registered in the dashboard are accepted, each
    with its own signing key.
  - Signed reports: the gateway forwards the raw packet ("raw" hex). For every
    registered tree the server checks the HMAC-SHA256 tag and the
    (boot epoch, counter) pair, and rejects unsigned, forged and replayed
    packets (protocol.py). Rejections go to /api/security, the live socket and
    the phone.
  - Phone alerts through ntfy (alerts.py, NTFY_URL).
  - DASH_PASSWORD protects the dashboard API and live socket. After
    LOGIN_MAX_FAILS wrong passwords an address is locked out for LOGIN_LOCK_S
    (and a phone alert goes out). Serve over HTTPS with Dashboard/Caddyfile
    (Dashboard/docker-compose.yml runs the whole cloud server).

The browser gets the current state from the REST API and live updates over /ws.

Run:  MQTT_HOST=localhost uvicorn app:app --port 8000   (or DEMO=1 to simulate three trees)
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import math
import os
import random
import secrets
import sqlite3
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

import alerts
import mqtt_logins
import protocol

DB_PATH = Path(os.getenv("DB_PATH", Path(__file__).with_name("sylvaecho.db")))
MQTT_HOST = os.getenv("MQTT_HOST", "")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USER", "")
MQTT_PASS = os.getenv("MQTT_PASS", "")
MQTT_TLS = os.getenv("MQTT_TLS", "0") == "1"      # only when the broker is on another machine
MQTT_CA = os.getenv("MQTT_CA", "")                # CA file for MQTT_TLS (empty: system CAs)
DEMO = os.getenv("DEMO", "0") == "1"
# Broker logins for registered gateways are written here (empty: not managed by this server).
MQTT_PASSWD_FILE = os.getenv("MQTT_PASSWD_FILE", "")
# How gateways reach the broker, for the settings shown when a gateway is registered.
PUBLIC_MQTT_HOST = os.getenv("PUBLIC_MQTT_HOST", "localhost")
PUBLIC_MQTT_PORT = int(os.getenv("PUBLIC_MQTT_PORT", "1883"))
KEYS_PATH = Path(os.getenv("KEYS_PATH", Path(__file__).with_name("keys.json")))
DASH_PASSWORD = os.getenv("DASH_PASSWORD", "")
SESSION_S = 7 * 86400
LOGIN_MAX_FAILS = int(os.getenv("LOGIN_MAX_FAILS", "5"))     # wrong passwords from one address ...
LOGIN_LOCK_S = int(os.getenv("LOGIN_LOCK_S", "900"))         # ... lock it out for 15 min
DUP_WINDOW_S = 10  # the same packet heard twice within seconds (two gateways) is a duplicate, not an attack
OFFLINE_AFTER_S = 75 * 60  # a node reports every 30 min; two missed reports = offline

# Invented names for the demo trees (DEMO=1) and for keys.json entries imported without a name.
NODE_NAMES = {1: "Teak Ridge", 2: "Rosewood Bend", 3: "Laurel Slope"}

DEFAULT_SETTINGS = {
    "risk_alert": 60,          # slope-risk index that raises a warning
    "rain_alert_mm_h": 10,     # matches the SC-1 default (50 tips per hour)
    "low_batt_pct": 15,
    "guard_armed": True,       # chainsaw alerts notify
    "energy_saver": False,
    "storm_watch": False,
}


# ------------------------------------------------------------------ storage
def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


DB = db()
DB_LOCK = threading.Lock()
with DB_LOCK:
    DB.executescript(
        """
        CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            node INTEGER NOT NULL,
            seq INTEGER NOT NULL,
            type TEXT NOT NULL,
            body TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS reports_node_ts ON reports(node, ts);
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS auth_state (node INTEGER PRIMARY KEY, epoch INTEGER, counter INTEGER,
                                               last_raw TEXT, last_ts REAL);
        CREATE TABLE IF NOT EXISTS auth_epochs (node INTEGER, epoch INTEGER, PRIMARY KEY (node, epoch));
        CREATE TABLE IF NOT EXISTS security (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, node INTEGER,
                                             reason TEXT, detail TEXT, raw TEXT, demo INTEGER);
        CREATE TABLE IF NOT EXISTS trees (node INTEGER PRIMARY KEY, name TEXT NOT NULL, species TEXT,
                                          lat REAL, lon REAL, notes TEXT, key TEXT NOT NULL,
                                          active INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL,
                                          demo INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS gateways (id TEXT PRIMARY KEY, mac TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                                             location TEXT, pw_hash TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
                                             created REAL NOT NULL, last_seen REAL, status TEXT, status_ts REAL,
                                             rx INTEGER NOT NULL DEFAULT 0, rejected INTEGER NOT NULL DEFAULT 0,
                                             stats TEXT);
        """
    )
    if "gw" not in {r[1] for r in DB.execute("PRAGMA table_info(security)")}:
        DB.execute("ALTER TABLE security ADD COLUMN gw TEXT")  # databases from before gateway registration
    DB.commit()


def get_settings() -> dict[str, Any]:
    with DB_LOCK:
        rows = DB.execute("SELECT key, value FROM settings").fetchall()
    s = dict(DEFAULT_SETTINGS)
    s.update({r["key"]: json.loads(r["value"]) for r in rows})
    return s


def put_settings(patch: dict[str, Any]) -> dict[str, Any]:
    with DB_LOCK:
        for k, v in patch.items():
            if k in DEFAULT_SETTINGS:
                DB.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (k, json.dumps(v)),
                )
        DB.commit()
    return get_settings()


# ------------------------------------------------------------------ registry: trees and gateways
def demo_key(node: int) -> bytes:
    """Fixed, public keys for the simulator only. Never use them on real nodes."""
    return hashlib.sha256(f"sylvaecho-demo-key-{node}".encode()).digest()


TREES: dict[int, dict[str, Any]] = {}  # registered trees by node id, with their signing keys


def load_trees() -> None:
    with DB_LOCK:
        rows = DB.execute("SELECT * FROM trees").fetchall()
    TREES.clear()
    TREES.update({r["node"]: dict(r) for r in rows})


def add_tree(node: int, name: str, key: bytes, demo: bool = False, **meta: Any) -> None:
    with DB_LOCK:
        DB.execute(
            "INSERT INTO trees(node, name, species, lat, lon, notes, key, active, created, demo) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (node, name, meta.get("species"), meta.get("lat"), meta.get("lon"), meta.get("notes"),
             key.hex(), time.time(), int(demo)),
        )
        DB.commit()


def import_old_keys() -> None:
    """Trees from keys.json (the file used before the registry) and, with DEMO=1, the simulated trees."""
    load_trees()
    if KEYS_PATH.exists():
        for node, hexkey in json.loads(KEYS_PATH.read_text()).items():
            n = int(node)
            if n not in TREES and len(bytes.fromhex(hexkey)) == 32:
                add_tree(n, NODE_NAMES.get(n, f"Tree {n:02d}"), bytes.fromhex(hexkey))
                print(f"registry: imported node {n} from {KEYS_PATH.name}")
    if DEMO:
        for n, name in NODE_NAMES.items():
            if n not in TREES:
                add_tree(n, name, demo_key(n), demo=True, notes="simulated tree (DEMO=1)")
    load_trees()


def tree_name(node: Any) -> str:
    if not isinstance(node, int):
        return "unknown node"
    t = TREES.get(node)
    return t["name"] if t else f"node {node}"


def get_gateway(gw: str) -> dict[str, Any] | None:
    with DB_LOCK:
        row = DB.execute("SELECT * FROM gateways WHERE id = ?", (gw,)).fetchone()
    return dict(row) if row else None


def gateway_online(g: dict[str, Any]) -> bool:
    """The gateway's retained status message (with a last will) says online/offline; old firmware: recent traffic."""
    if g.get("status") in ("online", "offline"):
        return g["status"] == "online"
    return bool(g.get("last_seen")) and time.time() - g["last_seen"] < OFFLINE_AFTER_S


def sync_broker_logins() -> bool:
    """Write the broker's password file: this server's own login plus every active gateway."""
    if not MQTT_PASSWD_FILE:
        return False
    path = Path(MQTT_PASSWD_FILE)
    current = mqtt_logins.read_passwd_file(path)
    entries: list[tuple[str, str]] = []
    if MQTT_USER and MQTT_PASS:
        old = current.get(MQTT_USER)
        keep = old if old and mqtt_logins.check_password(old, MQTT_PASS) else None  # no reload on every restart
        entries.append((MQTT_USER, keep or mqtt_logins.hash_password(MQTT_PASS)))
    with DB_LOCK:
        rows = DB.execute("SELECT id, pw_hash FROM gateways WHERE active = 1 ORDER BY id").fetchall()
    entries += [(r["id"], r["pw_hash"]) for r in rows]
    changed = mqtt_logins.write_passwd_file(path, entries)
    if changed:
        print(f"broker: wrote {len(rows)} gateway login(s) to {path}")
    return changed


class Rejected(Exception):
    def __init__(self, reason: str, detail: str, status: int):
        super().__init__(detail)
        self.reason, self.detail, self.status = reason, detail, status


class Duplicate(Exception):
    pass


def verify(report: dict[str, Any]) -> dict[str, Any]:
    """
    Check a gateway report. Returns the report to store, rebuilt from the raw
    bytes when they are present (the raw bytes are what the tag protects).
    Raises Rejected for unsigned/forged/replayed packets from keyed nodes and
    Duplicate for the same packet heard twice.
    """
    raw_hex = report.get("raw")
    node = report.get("node")
    if raw_hex:
        try:
            raw = bytes.fromhex(raw_hex)
            decoded = protocol.decode(raw)
        except ValueError as e:
            raise Rejected("malformed", f"raw packet does not decode: {e}", 422)
        node = decoded["node"]
        merged = {**decoded, **{k: report[k] for k in ("rssi", "snr", "demo") if k in report}}
    else:
        raw, merged = None, dict(report)
    tree = TREES.get(node) if isinstance(node, int) else None
    if tree is None:
        raise Rejected("unregistered_node", f"node {node} is not a registered tree", 403)
    if not tree["active"]:
        raise Rejected("retired_node", f"node {node} ({tree['name']}) is retired", 403)
    key = bytes.fromhex(tree["key"])

    if raw is None or "auth" not in merged:
        raise Rejected("unsigned", "unsigned packet from a node that has a key", 403)
    if not protocol.tag_ok(raw, key):
        raise Rejected("bad_tag", "authentication tag does not match (forged or altered)", 403)

    epoch, counter = merged["auth"]["epoch"], merged["auth"]["counter"]
    now = time.time()
    with DB_LOCK:
        st = DB.execute("SELECT * FROM auth_state WHERE node = ?", (node,)).fetchone()
        if st and st["last_raw"] == raw_hex and now - st["last_ts"] < DUP_WINDOW_S:
            raise Duplicate()
        if st and epoch == st["epoch"]:
            if counter <= st["counter"]:
                raise Rejected("replay", f"counter {counter} already used (last {st['counter']})", 409)
        else:
            seen = DB.execute("SELECT 1 FROM auth_epochs WHERE node = ? AND epoch = ?", (node, epoch)).fetchone()
            if seen:
                raise Rejected("replay", f"packet from an earlier boot (epoch {epoch})", 409)
            if st:
                print(f"auth: node {node} rebooted (epoch {st['epoch']} -> {epoch})")
        DB.execute("INSERT OR IGNORE INTO auth_epochs(node, epoch) VALUES(?, ?)", (node, epoch))
        DB.execute(
            "INSERT INTO auth_state(node, epoch, counter, last_raw, last_ts) VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(node) DO UPDATE SET epoch=excluded.epoch, counter=excluded.counter, "
            "last_raw=excluded.last_raw, last_ts=excluded.last_ts",
            (node, epoch, counter, raw_hex, now),
        )
        DB.commit()
    merged["verified"] = True
    return merged


REJECT_LABELS = {
    "replay": "Replayed packet rejected", "bad_tag": "Forged packet rejected",
    "unsigned": "Unsigned packet rejected", "malformed": "Malformed packet rejected",
    "unregistered_node": "Unregistered tree rejected", "retired_node": "Retired tree rejected",
    "unknown_gateway": "Unknown gateway rejected", "revoked_gateway": "Revoked gateway rejected",
}


def record_security(rej: Rejected, report: dict[str, Any], gw: str | None = None) -> dict[str, Any]:
    node = report.get("node")
    if report.get("raw"):
        try:
            node = protocol.decode(bytes.fromhex(report["raw"]))["node"]
        except ValueError:
            pass
    if not isinstance(node, int):
        node = None
    ev = {"ts": time.time(), "node": node, "gw": gw, "reason": rej.reason, "detail": rej.detail,
          "demo": bool(report.get("demo"))}
    with DB_LOCK:
        DB.execute("INSERT INTO security(ts, node, reason, detail, raw, demo, gw) VALUES(?, ?, ?, ?, ?, ?, ?)",
                   (ev["ts"], node, rej.reason, rej.detail, report.get("raw"), int(ev["demo"]), gw))
        DB.commit()
    HUB.send_threadsafe({"event": "security", "security": ev})
    name = tree_name(node) if node is not None else (gw or "unknown sender")
    label = REJECT_LABELS.get(rej.reason, "Packet rejected")
    alerts.notify(node if node is not None else -1, f"security-{rej.reason}",
                  f"{'[demo] ' if ev['demo'] else ''}{label}", f"{name}: {rej.detail}", "high", "lock")
    print(f"security: {label} ({name}{', via ' + gw if gw and node is not None else ''}): {rej.detail}")
    return ev


# ------------------------------------------------------------------ derived values
def slope_risk(r: dict[str, Any]) -> int | None:
    """
    0-100 slope-risk index from antecedent rain, soil moisture and tree tilt.
    A screening heuristic for the dashboard, not a calibrated landslide model:
    rain in the last 24 h and 3 days, wet soil and tilt away from the
    installed baseline all push it up.
    """
    sc1 = r.get("sc1")
    if not sc1:
        return None
    rain = sc1.get("rain_mm") or {}
    r24 = min(float(rain.get("24h", 0)) / 120.0, 1.0)      # 120 mm/day = very heavy
    r72 = min(float(rain.get("3d", 0)) / 250.0, 1.0)
    soil = sc1.get("soil_pct")
    wet = 0.0 if soil is None else min(max((soil - 30) / 60.0, 0.0), 1.0)
    tilt = math.hypot(float(r.get("tilt_x", 0)), float(r.get("tilt_y", 0)))
    lean = min(tilt / 3.0, 1.0)                              # 3 degrees = alert level
    score = 100 * (0.35 * r24 + 0.25 * r72 + 0.2 * wet + 0.2 * lean)
    return int(round(score))


def decorate(row: sqlite3.Row) -> dict[str, Any]:
    body = json.loads(row["body"])
    body["ts"] = row["ts"]
    body["risk"] = slope_risk(body)
    return body


def store(report: dict[str, Any], ts: float | None = None) -> dict[str, Any] | None:
    """Save a gateway report. Returns the decorated report, or None for a duplicate."""
    if "node" not in report or "seq" not in report or "type" not in report:
        raise ValueError("not a SylvaEcho report")
    ts = ts or time.time()
    with DB_LOCK:
        dup = DB.execute(
            "SELECT 1 FROM reports WHERE node = ? AND seq = ? AND ts > ?",
            (report["node"], report["seq"], ts - 3600),
        ).fetchone()
        if dup:
            return None
        cur = DB.execute(
            "INSERT INTO reports(ts, node, seq, type, body) VALUES(?, ?, ?, ?, ?)",
            (ts, int(report["node"]), int(report["seq"]), str(report["type"]), json.dumps(report)),
        )
        DB.commit()
        row = DB.execute("SELECT * FROM reports WHERE id = ?", (cur.lastrowid,)).fetchone()
    return decorate(row)


def node_summary(node: int) -> dict[str, Any]:
    with DB_LOCK:
        row = DB.execute(
            "SELECT * FROM reports WHERE node = ? ORDER BY ts DESC LIMIT 1", (node,)
        ).fetchone()
        last_sc1 = DB.execute(
            "SELECT * FROM reports WHERE node = ? AND body LIKE '%\"sc1\"%' ORDER BY ts DESC LIMIT 1",
            (node,),
        ).fetchone()
        count = DB.execute("SELECT COUNT(*) FROM reports WHERE node = ?", (node,)).fetchone()[0]
    latest = decorate(row) if row else None
    age = time.time() - row["ts"] if row else None
    return {
        "node": node,
        "name": tree_name(node),
        "registered": node in TREES and bool(TREES[node]["active"]),
        "species": (TREES.get(node) or {}).get("species"),
        "online": age is not None and age < OFFLINE_AFTER_S,
        "age_s": age,
        "reports": count,
        "latest": latest,
        "latest_sc1": decorate(last_sc1) if last_sc1 else None,
    }


# ------------------------------------------------------------------ live push
class Hub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()
        self.loop: asyncio.AbstractEventLoop | None = None

    async def send(self, msg: dict[str, Any]) -> None:
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_json(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    def send_threadsafe(self, msg: dict[str, Any]) -> None:
        if self.loop:
            asyncio.run_coroutine_threadsafe(self.send(msg), self.loop)


HUB = Hub()


LAST_RISK: dict[int, int] = {}


def phone_alerts(r: dict[str, Any]) -> None:
    """Send phone alerts for this report (rate-limited per node and kind in alerts.py)."""
    node, name = r["node"], tree_name(r["node"])
    demo = "[demo] " if r.get("demo") else ""
    s = get_settings()
    if r["type"] == "logging_alert" and s["guard_armed"]:
        alerts.notify(node, "saw", f"{demo}Chainsaw at {name}",
                      f"Vibration and sound agree (saw score {r['saw']}). Signal {r.get('rssi')} dBm.", "urgent", "rotating_light")
    elif r["type"] == "tilt_alert":
        alerts.notify(node, "tilt", f"{demo}Tree tilt at {name}",
                      f"{r['tilt_x']:+.1f} / {r['tilt_y']:+.1f} degrees from the installed position.", "high", "warning")
    sc1 = r.get("sc1") or {}
    a = sc1.get("alerts") or {}
    if a.get("rain"):
        alerts.notify(node, "rain", f"{demo}Heavy rain at {name}", f"{sc1['rain_mm']['1h']} mm in the last hour.", "high", "cloud_with_rain")
    if a.get("low_batt"):
        alerts.notify(node, "batt", f"{demo}Low battery at {name}", f"{sc1['soc']}% ({sc1['vbat_v']} V).", "default", "battery")
    if a.get("borer"):
        alerts.notify(node, "borer", f"{demo}Borer activity at {name}", f"Borer index {sc1['borer']}.", "high", "bug")
    risk = r.get("risk")
    if risk is not None:
        prev = LAST_RISK.get(node, 0)
        LAST_RISK[node] = risk
        if prev < s["risk_alert"] <= risk:
            alerts.notify(node, "risk", f"{demo}Slope risk {risk} at {name}",
                          f"Above the alert level {s['risk_alert']}: rain {sc1.get('rain_mm', {}).get('24h', '?')} mm in 24 h, soil {sc1.get('soil_pct')}%.",
                          "high", "warning")


def accept(report: dict[str, Any], ts: float | None = None, gw: str | None = None) -> dict[str, Any] | None:
    """Verify, store and push a report (gw: the registered gateway that relayed it). Raises Rejected for a bad packet."""
    try:
        report = verify(report)
    except Duplicate:
        return None
    except Rejected as rej:
        record_security(rej, report, gw)
        raise
    report.pop("raw", None)
    if gw:
        report["gw"] = gw
    saved = store(report, ts)
    if saved:
        HUB.send_threadsafe({"event": "report", "report": saved})
        phone_alerts(saved)
    return saved


# ------------------------------------------------------------------ MQTT: the one uplink
MQTT_STATE: dict[str, Any] = {"connected": False}


def check_gateway(gw: str, report: dict[str, Any]) -> None:
    """The broker already checked the gateway's password and that it publishes only under its
    own name; here the gateway must also be registered and active in the dashboard."""
    g = get_gateway(gw) if mqtt_logins.is_gateway_id(gw) else None
    if g is None:
        rej = Rejected("unknown_gateway", f"{gw} is not a registered gateway", 403)
    elif not g["active"]:
        rej = Rejected("revoked_gateway", f"{gw} ({g['name']}) has been revoked", 403)
    else:
        return
    record_security(rej, report, gw)
    raise rej


def count_gateway(gw: str, ok: bool) -> None:
    with DB_LOCK:
        DB.execute(f"UPDATE gateways SET last_seen = ?, {'rx = rx' if ok else 'rejected = rejected'} + 1 WHERE id = ?",
                   (time.time(), gw))
        DB.commit()


def gateway_message(gw: str, kind: str, payload: bytes) -> None:
    """sylvaecho/<gw>/status (online/offline, retained, last will) and sylvaecho/<gw>/stats (JSON)."""
    g = get_gateway(gw)
    if g is None:
        print(f"mqtt: {kind} from unregistered gateway {gw} ignored")
        return
    now = time.time()
    with DB_LOCK:
        if kind == "status":
            st = payload.decode(errors="replace").strip()[:16]
            DB.execute("UPDATE gateways SET status = ?, status_ts = ?, last_seen = ? WHERE id = ?", (st, now, now, gw))
        else:
            DB.execute("UPDATE gateways SET stats = ?, last_seen = ? WHERE id = ?",
                       (payload.decode(errors="replace")[:1000], now, gw))
        DB.commit()
    if kind == "status":
        HUB.send_threadsafe({"event": "gateway", "gateway": {"id": gw, "status": st}})


def start_mqtt() -> None:
    if not MQTT_HOST:
        return
    import paho.mqtt.client as mqtt

    def on_connect(c, _u, _flags, reason, _props=None):
        MQTT_STATE["connected"] = not reason.is_failure
        if reason.is_failure:
            print(f"mqtt: connect refused: {reason}")
            return
        c.subscribe("sylvaecho/#")
        print(f"mqtt: subscribed to sylvaecho/# on {MQTT_HOST}:{MQTT_PORT}")

    def on_disconnect(*_a):
        MQTT_STATE["connected"] = False

    def on_message(_c, _u, msg):
        # sylvaecho/<gw>/<node>/<type>  reports;  sylvaecho/<gw>/status, sylvaecho/<gw>/stats
        parts = msg.topic.split("/")
        if len(parts) == 3 and parts[2] in ("status", "stats"):
            gateway_message(parts[1], parts[2], msg.payload)
            return
        if len(parts) != 4:
            print(f"mqtt: ignored {msg.topic} (expected sylvaecho/<gateway>/<node>/<type>)")
            return
        gw = parts[1]
        try:
            report = json.loads(msg.payload)
            if not isinstance(report, dict):
                raise ValueError("not a JSON object")
        except ValueError as e:
            print(f"mqtt: skipped {msg.topic}: {e}")
            return
        try:
            check_gateway(gw, report)
        except Rejected:
            return  # logged as a security event
        try:
            accept(report, gw=gw)
            count_gateway(gw, True)
        except Rejected:
            count_gateway(gw, False)  # already logged as a security event
        except (ValueError, KeyError) as e:
            print(f"mqtt: skipped {msg.topic}: {e}")

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"canopy-server-{secrets.token_hex(3)}")
    if MQTT_USER:
        client.username_pw_set(MQTT_USER, MQTT_PASS)
    if MQTT_TLS:
        client.tls_set(ca_certs=MQTT_CA or None)
    client.on_connect, client.on_disconnect, client.on_message = on_connect, on_disconnect, on_message
    client.reconnect_delay_set(1, 30)
    client.connect_async(MQTT_HOST, MQTT_PORT)
    client.loop_start()


# ------------------------------------------------------------------ demo simulator
class Sim:
    """Trees reporting every few seconds with a 24 h day compressed into 12 min (DEMO=1),
    also used by tools/fake_gateway.py to make sample reports for any registered tree."""

    DAY_S = 720.0

    def __init__(self, keys: dict[int, bytes] | None = None) -> None:
        self.keys = keys or {n: demo_key(n) for n in NODE_NAMES}
        nodes = list(self.keys)
        self.seq = {n: random.randint(0, 500) for n in nodes}
        self.soc = {n: {1: 82.0, 2: 64.0, 3: 41.0}.get(n, 76.0) for n in nodes}
        self.rain_hist = {n: [] for n in nodes}  # (ts, mm)
        self.storm_until = 0.0
        self.epoch = {n: secrets.randbits(32) for n in nodes}  # a fresh "boot" per run
        self.counter = {n: 0 for n in nodes}

    def hour(self, t: float) -> float:
        return (t % self.DAY_S) / self.DAY_S * 24.0

    def report(self, node: int, t: float, kind: str = "report") -> dict[str, Any]:
        h = self.hour(t)
        sun = max(0.0, math.sin((h - 6) / 12 * math.pi))
        dawn = math.exp(-((h - 6.2) ** 2) / 0.8) + 0.6 * math.exp(-((h - 18.3) ** 2) / 0.8)
        storm = t < self.storm_until
        if not storm and random.random() < 0.004:
            self.storm_until = t + random.uniform(60, 150)
        mm = random.uniform(1.2, 4.0) if storm and node != 2 else (0.2 if random.random() < 0.03 else 0)
        self.rain_hist[node].append((t, mm))
        self.rain_hist[node] = [(a, b) for a, b in self.rain_hist[node] if t - a < self.DAY_S * 15]

        def rain_since(days: float) -> float:
            return round(sum(b for a, b in self.rain_hist[node] if t - a < days * self.DAY_S), 1)

        charging = sun > 0.2
        i_ma = -18.0 * sun + random.uniform(-1, 1) if charging else random.uniform(0.3, 1.8)
        self.soc[node] = max(5.0, min(100.0, self.soc[node] - i_ma * 0.02))
        temp = 22 + 7 * sun + random.uniform(-0.4, 0.4) - (3 if storm else 0)
        soil = min(95, 35 + 25 * (rain_since(1) / 40) + node * 4)
        tilt_base = {1: 0.3, 2: -0.2, 3: 1.4}.get(node, 0.4)
        saw = random.randint(70, 92) if kind == "logging_alert" else random.randint(0, 8)
        self.seq[node] = (self.seq[node] + 1) % 65536
        return {
            "node": node,
            "seq": self.seq[node],
            "type": kind,
            "rssi": random.randint(-112, -88) - node * 3,
            "snr": round(random.uniform(-6, 9), 1),
            "flags": {"charge_temp": temp > 45, "sensor_fault": False},
            "buzz": int(min(100, 70 * sun * random.uniform(0.6, 1.1))),
            "bird": int(min(100, 25 + 70 * dawn * random.uniform(0.8, 1.1) + 10 * sun)),
            "saw": saw,
            "tilt_x": round(tilt_base + (0.02 * rain_since(3) if node == 3 else 0) + random.uniform(-0.05, 0.05), 1),
            "tilt_y": round(random.uniform(-0.2, 0.2), 1),
            "temp_c": round(temp, 2),
            "rh": int(min(99, 62 + 25 * (1 - sun) + (20 if storm else 0))),
            "press_hpa": round(1008 - (6 if storm else 0) + random.uniform(-0.5, 0.5), 1),
            "sc1": {
                "vbat_v": round(3.05 + 0.3 * self.soc[node] / 100 + (0.15 if charging else 0), 3),
                "ibat_ma": round(i_ma, 1),
                "soc": int(self.soc[node]),
                "status": (2 if rain_since(1 / 24) >= 10 else 0) | (4 if self.soc[node] < 15 else 0),
                "cell_c": round(temp + 1.2, 2),
                "soil_c": round(24 + 2 * sun, 2),
                "soil_pct": int(soil),
                "borer": random.randint(0, 6) if node != 2 else random.randint(8, 30),
                "rain_mm": {
                    "1h": rain_since(1 / 24), "24h": rain_since(1), "3d": rain_since(3),
                    "5d": rain_since(5), "7d": rain_since(7), "15d": rain_since(15),
                },
                "alerts": {"rain": rain_since(1 / 24) >= 10, "low_batt": self.soc[node] < 15, "borer": False},
            },
            "demo": True,
        }

    def signed(self, rep: dict[str, Any]) -> dict[str, Any]:
        """Pack and sign like a real node, so the demo goes through the same checks."""
        n = rep["node"]
        self.counter[n] += 1
        raw = protocol.seal(protocol.pack(rep), self.keys[n], self.epoch[n], self.counter[n])
        return {**rep, "raw": raw.hex()}

    def backfill(self) -> None:
        """Fill the last 24 compressed hours so charts and the timeline have data."""
        with DB_LOCK:
            have = DB.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
        if have:
            return
        now = time.time()
        t = now - self.DAY_S
        while t < now:
            for n in self.keys:
                store(self.report(n, t), ts=t)
            t += 15.0

    def run(self) -> None:
        self.backfill()
        while True:
            t = time.time()
            for n in self.keys:
                kind = "report"
                if n == 1 and random.random() < 0.02:
                    kind = "logging_alert"
                try:
                    accept(self.signed(self.report(n, t, kind)))
                except Rejected:
                    pass
            time.sleep(5)


# ------------------------------------------------------------------ login
SESSIONS: dict[str, float] = {}


def session_ok(token: str | None) -> bool:
    if not DASH_PASSWORD:
        return True
    exp = SESSIONS.get(token or "")
    return exp is not None and exp > time.time()


def require_user(authorization: str | None = Header(default=None)) -> None:
    token = authorization[7:] if authorization and authorization.startswith("Bearer ") else None
    if not session_ok(token):
        raise HTTPException(401, "login required")


# ------------------------------------------------------------------ API
@asynccontextmanager
async def lifespan(_app: FastAPI):
    HUB.loop = asyncio.get_running_loop()
    import_old_keys()
    sync_broker_logins()
    start_mqtt()
    if DEMO:
        threading.Thread(target=Sim().run, daemon=True).start()
        print("demo: simulating 3 trees (DEMO=1), packets signed with public demo keys")
    print(f"uplink: MQTT {MQTT_HOST + ':' + str(MQTT_PORT) + (' (TLS)' if MQTT_TLS else '') if MQTT_HOST else 'off (set MQTT_HOST)'}")
    with DB_LOCK:
        ngw = DB.execute("SELECT COUNT(*) FROM gateways WHERE active = 1").fetchone()[0]
    print(f"registry: {sum(1 for t in TREES.values() if t['active'])} tree(s), {ngw} gateway(s); "
          f"broker logins {'written to ' + MQTT_PASSWD_FILE if MQTT_PASSWD_FILE else 'not managed (MQTT_PASSWD_FILE unset)'}")
    print(f"login: {'password required' if DASH_PASSWORD else 'OFF (set DASH_PASSWORD)'}; "
          f"phone alerts: {'ntfy on' if alerts.enabled() else 'off (set NTFY_URL)'}")
    yield


# No public API docs: the API is only for this dashboard (API_DOCS=1 turns them on for development).
_docs = os.getenv("API_DOCS", "0") == "1"
app = FastAPI(title="SylvaEcho dashboard API", lifespan=lifespan,
              docs_url="/api/docs" if _docs else None, redoc_url=None,
              openapi_url="/api/openapi.json" if _docs else None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:3000").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)


class Login(BaseModel):
    password: str


@app.get("/api/session")
def session(authorization: str | None = Header(default=None)):
    token = authorization[7:] if authorization and authorization.startswith("Bearer ") else None
    return {"auth_required": bool(DASH_PASSWORD), "ok": session_ok(token)}


LOGIN_FAILS: dict[str, list[float]] = {}  # client address -> times of recent wrong passwords


@app.post("/api/login")
async def login(body: Login, request: Request):
    if not DASH_PASSWORD:
        return {"token": "", "expires_in": 0}
    # Behind Caddy the client address comes from X-Forwarded-For, which Caddy sets itself.
    ip = request.client.host if request.client else "unknown"
    now = time.time()
    if len(LOGIN_FAILS) > 10000:  # keep memory bounded
        for k in [k for k, v in LOGIN_FAILS.items() if now - v[-1] > LOGIN_LOCK_S]:
            del LOGIN_FAILS[k]
    fails = [t for t in LOGIN_FAILS.get(ip, []) if now - t < LOGIN_LOCK_S]
    if len(fails) >= LOGIN_MAX_FAILS:
        wait = int(LOGIN_LOCK_S - (now - fails[-LOGIN_MAX_FAILS])) // 60 + 1
        raise HTTPException(429, f"too many wrong passwords from this address, try again in {wait} min")
    if not hmac.compare_digest(body.password.encode(), DASH_PASSWORD.encode()):
        fails.append(now)
        LOGIN_FAILS[ip] = fails
        print(f"login: wrong password from {ip} ({len(fails)}/{LOGIN_MAX_FAILS})")
        if len(fails) >= LOGIN_MAX_FAILS:
            alerts.notify(-1, f"login-lock-{ip}", "Dashboard login locked",
                          f"{LOGIN_MAX_FAILS} wrong passwords from {ip}; locked for {LOGIN_LOCK_S // 60} min.", "high", "lock")
        await asyncio.sleep(1.0)  # slow down guessing
        raise HTTPException(401, "wrong password")
    LOGIN_FAILS.pop(ip, None)
    print(f"login: signed in from {ip}")
    token = secrets.token_urlsafe(32)
    SESSIONS[token] = time.time() + SESSION_S
    return {"token": token, "expires_in": SESSION_S}


@app.post("/api/logout", dependencies=[Depends(require_user)])
def logout(authorization: str | None = Header(default=None)):
    SESSIONS.pop((authorization or "")[7:], None)
    return {"ok": True}


@app.get("/api/security", dependencies=[Depends(require_user)])
def security(limit: int = 30):
    with DB_LOCK:
        rows = DB.execute("SELECT ts, node, gw, reason, detail, demo FROM security ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        counts = dict(DB.execute("SELECT reason, COUNT(*) FROM security GROUP BY reason").fetchall())
    return {"events": [dict(r) | {"demo": bool(r["demo"])} for r in rows], "counts": counts,
            "keys": sorted(n for n, t in TREES.items() if t["active"]),
            "alerts": {"ntfy": alerts.enabled(), "recent": alerts.sent_log[-10:]}}


@app.get("/api/nodes", dependencies=[Depends(require_user)])
def nodes():
    with DB_LOCK:
        ids = {r[0] for r in DB.execute("SELECT DISTINCT node FROM reports")}
        gws = [dict(r) for r in DB.execute("SELECT id, name, status, last_seen FROM gateways WHERE active = 1 ORDER BY id")]
    ids |= {n for n, t in TREES.items() if t["active"]}  # registered trees show before their first report
    ids = sorted(ids)
    return {
        "nodes": [node_summary(n) for n in ids],
        "demo": DEMO,
        "server_time": time.time(),
        # Length of one day in seconds: the demo compresses 24 h into 12 min.
        "day_s": Sim.DAY_S if DEMO else 86400,
        "settings": get_settings(),
        # The one uplink: is this server connected to its MQTT broker, and what did the gateway last say?
        "uplink": {"mqtt": MQTT_STATE["connected"] if MQTT_HOST else None,
                   "gateways": [{"id": g["id"], "name": g["name"], "online": gateway_online(g)} for g in gws]},
    }


@app.get("/api/nodes/{node}/last-packet", dependencies=[Depends(require_user)])
def last_packet(node: int):
    """The last accepted signed packet, as an attacker could record it over the air (for tools/attack_test.py)."""
    with DB_LOCK:
        st = DB.execute("SELECT last_raw, last_ts FROM auth_state WHERE node = ?", (node,)).fetchone()
    if not st:
        raise HTTPException(404, "no signed packet from this node yet")
    return {"node": node, "raw": st["last_raw"], "ts": st["last_ts"]}


@app.get("/api/nodes/{node}/history", dependencies=[Depends(require_user)])
def history(node: int, hours: float = 24, limit: int = 600):
    since = time.time() - hours * 3600
    with DB_LOCK:
        rows = DB.execute(
            "SELECT * FROM reports WHERE node = ? AND ts >= ? ORDER BY ts", (node, since)
        ).fetchall()
    step = max(1, len(rows) // limit)
    return {"node": node, "reports": [decorate(r) for r in rows[::step]]}


def classify(r: dict[str, Any]) -> tuple[str, str, str] | None:
    """(kind, title, detail) for a report worth listing in the soundscape, else None."""
    sc1 = r.get("sc1") or {}
    if r["type"] == "logging_alert":
        return "saw", "Chainsaw confirmed", f"saw score {r['saw']} · vibration + audio agree"
    if r["type"] == "tilt_alert":
        return "tilt", "Tree tilt alert", f"{r['tilt_x']:+.1f}° / {r['tilt_y']:+.1f}° from baseline"
    if sc1.get("borer", 0) >= 20:
        return "borer", "Borer clicks", f"index {sc1['borer']} · night listen"
    if (sc1.get("rain_mm") or {}).get("1h", 0) >= 4:
        return "rain", "Heavy rain", f"{sc1['rain_mm']['1h']} mm in the last hour"
    if r.get("bird", 0) >= 80:
        return "bird", "Dawn chorus", f"bird activity {r['bird']}"
    if r.get("buzz", 0) >= 60:
        return "buzz", "Pollinator buzz", f"wingbeat index {r['buzz']}"
    return None


@app.get("/api/events", dependencies=[Depends(require_user)])
def events(limit: int = 30, node: int | None = None):
    """Recent acoustic and alert highlights, newest first, at most one per kind per node per 10 min."""
    q = "SELECT * FROM reports WHERE ts >= ?" + (" AND node = ?" if node else "") + " ORDER BY ts DESC"
    args: tuple = (time.time() - 86400 * 2,) + ((node,) if node else ())
    with DB_LOCK:
        rows = DB.execute(q, args).fetchall()
    out, last = [], {}
    for row in rows:
        r = decorate(row)
        c = classify(r)
        if not c:
            continue
        key = (r["node"], c[0])
        if key in last and last[key] - r["ts"] < 600:
            continue
        last[key] = r["ts"]
        out.append({"kind": c[0], "title": c[1], "detail": c[2], "node": r["node"],
                    "name": tree_name(r["node"]), "ts": r["ts"],
                    "demo": r.get("demo", False)})
        if len(out) >= limit:
            break
    # Rejected packets are part of the story too.
    with DB_LOCK:
        sec = DB.execute("SELECT ts, node, reason, detail, demo FROM security WHERE ts >= ? ORDER BY ts DESC LIMIT 10",
                         (time.time() - 86400 * 2,)).fetchall()
    for e in sec:
        if node and e["node"] != node:
            continue
        out.append({"kind": "security", "title": {"replay": "Replay blocked", "bad_tag": "Forgery blocked",
                                                  "unknown_gateway": "Unknown gateway blocked",
                                                  "revoked_gateway": "Revoked gateway blocked",
                                                  "unregistered_node": "Unregistered tree blocked"}.get(e["reason"], "Packet blocked"),
                    "detail": e["detail"], "node": e["node"], "name": tree_name(e["node"]) if e["node"] is not None else "network",
                    "ts": e["ts"], "demo": bool(e["demo"])})
    out.sort(key=lambda x: -x["ts"])
    return {"events": out[:limit]}


# ------------------------------------------------------------------ registry API
def public_tree(t: dict[str, Any]) -> dict[str, Any]:
    out = {k: t[k] for k in ("node", "name", "species", "lat", "lon", "notes", "created")}
    out |= {"active": bool(t["active"]), "demo": bool(t["demo"]),
            "key_id": hashlib.sha256(bytes.fromhex(t["key"])).hexdigest()[:8]}  # to tell keys apart, not the key
    return out


def public_gateway(g: dict[str, Any]) -> dict[str, Any]:
    out = {k: g[k] for k in ("id", "mac", "name", "location", "created", "last_seen", "status", "rx", "rejected")}
    out["active"] = bool(g["active"])
    out["online"] = bool(g["active"]) and gateway_online(g)
    try:
        out["stats"] = json.loads(g["stats"]) if g["stats"] else None
    except ValueError:
        out["stats"] = None
    return out


def node_config(node: int, key: str) -> str:
    return (f"# Firmware/src/config.h\n#define NODE_ID                 0x{node:04X}\n"
            f"# Firmware/secrets.conf\nCONFIG_SYLVAECHO_AUTH_KEY=\"{key}\"\n")


def gateway_config(gw: str, password: str) -> str:
    return (f"# Gateway_zephyr/secrets.conf (the gateway logs in as {gw}, from its own Wi-Fi MAC)\n"
            f"CONFIG_GW_MQTT_HOST=\"{PUBLIC_MQTT_HOST}\"\nCONFIG_GW_MQTT_PORT={PUBLIC_MQTT_PORT}\n"
            f"CONFIG_GW_MQTT_USER=\"{gw}\"\nCONFIG_GW_MQTT_PASS=\"{password}\"\n")


class TreeIn(BaseModel):
    node: int = Field(ge=1, le=65535)
    name: str = Field(min_length=1, max_length=40)
    species: str | None = Field(default=None, max_length=60)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    notes: str | None = Field(default=None, max_length=300)
    key: str | None = Field(default=None, description="64 hex digits; a new key is made when empty")


class TreePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    species: str | None = Field(default=None, max_length=60)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    notes: str | None = Field(default=None, max_length=300)
    active: bool | None = None


class GatewayIn(BaseModel):
    mac: str = Field(min_length=12, max_length=20)
    name: str = Field(min_length=1, max_length=40)
    location: str | None = Field(default=None, max_length=80)


class GatewayPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    location: str | None = Field(default=None, max_length=80)
    active: bool | None = None


@app.get("/api/registry", dependencies=[Depends(require_user)])
def registry():
    with DB_LOCK:
        gws = [dict(r) for r in DB.execute("SELECT * FROM gateways ORDER BY created")]
    return {
        "trees": [public_tree(t) for t in sorted(TREES.values(), key=lambda t: t["node"])],
        "gateways": [public_gateway(g) for g in gws],
        "broker": {"host": PUBLIC_MQTT_HOST, "port": PUBLIC_MQTT_PORT, "managed": bool(MQTT_PASSWD_FILE),
                   "connected": MQTT_STATE["connected"] if MQTT_HOST else None},
    }


@app.post("/api/trees", dependencies=[Depends(require_user)])
async def tree_add(body: TreeIn):
    if body.node in TREES:
        raise HTTPException(409, f"node {body.node} is already registered ({TREES[body.node]['name']})")
    if body.key:
        try:
            key = bytes.fromhex(body.key.strip())
        except ValueError:
            key = b""
        if len(key) != 32:
            raise HTTPException(422, "key must be 64 hex digits")
    else:
        key = secrets.token_bytes(32)
    add_tree(body.node, body.name.strip(), key, species=body.species, lat=body.lat, lon=body.lon, notes=body.notes)
    load_trees()
    await HUB.send({"event": "registry"})
    print(f"registry: tree {body.node} '{body.name}' registered")
    return {"tree": public_tree(TREES[body.node]), "key": key.hex(), "config": node_config(body.node, key.hex())}


@app.patch("/api/trees/{node}", dependencies=[Depends(require_user)])
async def tree_edit(node: int, body: TreePatch):
    if node not in TREES:
        raise HTTPException(404, "no such tree")
    patch = body.model_dump(exclude_unset=True)
    if "active" in patch:
        patch["active"] = int(bool(patch["active"]))
    if patch:
        with DB_LOCK:
            DB.execute(f"UPDATE trees SET {', '.join(k + ' = ?' for k in patch)} WHERE node = ?", (*patch.values(), node))
            DB.commit()
        load_trees()
        await HUB.send({"event": "registry"})
    return {"tree": public_tree(TREES[node])}


@app.post("/api/trees/{node}/key", dependencies=[Depends(require_user)])
async def tree_new_key(node: int):
    """A new signing key (the old one stops working at once): flash it into the node."""
    if node not in TREES:
        raise HTTPException(404, "no such tree")
    key = secrets.token_bytes(32)
    with DB_LOCK:
        DB.execute("UPDATE trees SET key = ?, demo = 0 WHERE node = ?", (key.hex(), node))
        DB.commit()
    load_trees()
    return {"tree": public_tree(TREES[node]), "key": key.hex(), "config": node_config(node, key.hex())}


@app.delete("/api/trees/{node}", dependencies=[Depends(require_user)])
async def tree_delete(node: int, purge: bool = False):
    """Remove a tree from the registry; purge=true also deletes its reports (for test trees)."""
    if node not in TREES:
        raise HTTPException(404, "no such tree")
    with DB_LOCK:
        DB.execute("DELETE FROM trees WHERE node = ?", (node,))
        DB.execute("DELETE FROM auth_state WHERE node = ?", (node,))
        if purge:
            DB.execute("DELETE FROM reports WHERE node = ?", (node,))
            DB.execute("DELETE FROM auth_epochs WHERE node = ?", (node,))
        DB.commit()
    load_trees()
    await HUB.send({"event": "registry"})
    return {"ok": True}


@app.post("/api/gateways", dependencies=[Depends(require_user)])
async def gateway_add(body: GatewayIn):
    try:
        mac = mqtt_logins.normalize_mac(body.mac)
    except ValueError as e:
        raise HTTPException(422, str(e))
    gw = mqtt_logins.gateway_id(mac)
    if get_gateway(gw):
        raise HTTPException(409, f"{mac} is already registered as {gw}")
    password = secrets.token_urlsafe(24)
    with DB_LOCK:
        DB.execute("INSERT INTO gateways(id, mac, name, location, pw_hash, active, created) VALUES(?, ?, ?, ?, ?, 1, ?)",
                   (gw, mac, body.name.strip(), body.location, mqtt_logins.hash_password(password), time.time()))
        DB.commit()
    sync_broker_logins()
    await HUB.send({"event": "registry"})
    print(f"registry: gateway {gw} ({mac}) '{body.name}' registered")
    return {"gateway": public_gateway(get_gateway(gw)), "password": password, "config": gateway_config(gw, password)}


@app.patch("/api/gateways/{gw}", dependencies=[Depends(require_user)])
async def gateway_edit(gw: str, body: GatewayPatch):
    if not get_gateway(gw):
        raise HTTPException(404, "no such gateway")
    patch = body.model_dump(exclude_unset=True)
    if "active" in patch:
        patch["active"] = int(bool(patch["active"]))
    if patch:
        with DB_LOCK:
            DB.execute(f"UPDATE gateways SET {', '.join(k + ' = ?' for k in patch)} WHERE id = ?", (*patch.values(), gw))
            DB.commit()
        if "active" in patch:
            sync_broker_logins()  # a revoked gateway loses its broker login
        await HUB.send({"event": "registry"})
    return {"gateway": public_gateway(get_gateway(gw))}


@app.post("/api/gateways/{gw}/password", dependencies=[Depends(require_user)])
async def gateway_new_password(gw: str):
    if not get_gateway(gw):
        raise HTTPException(404, "no such gateway")
    password = secrets.token_urlsafe(24)
    with DB_LOCK:
        DB.execute("UPDATE gateways SET pw_hash = ? WHERE id = ?", (mqtt_logins.hash_password(password), gw))
        DB.commit()
    sync_broker_logins()
    return {"gateway": public_gateway(get_gateway(gw)), "password": password, "config": gateway_config(gw, password)}


@app.delete("/api/gateways/{gw}", dependencies=[Depends(require_user)])
async def gateway_delete(gw: str):
    if not get_gateway(gw):
        raise HTTPException(404, "no such gateway")
    with DB_LOCK:
        DB.execute("DELETE FROM gateways WHERE id = ?", (gw,))
        DB.commit()
    sync_broker_logins()
    await HUB.send({"event": "registry"})
    return {"ok": True}


class SettingsPatch(BaseModel):
    risk_alert: int | None = None
    rain_alert_mm_h: float | None = None
    low_batt_pct: int | None = None
    guard_armed: bool | None = None
    energy_saver: bool | None = None
    storm_watch: bool | None = None


@app.get("/api/settings", dependencies=[Depends(require_user)])
def settings_get():
    return get_settings()


@app.put("/api/settings", dependencies=[Depends(require_user)])
async def settings_put(patch: SettingsPatch):
    s = put_settings({k: v for k, v in patch.model_dump().items() if v is not None})
    await HUB.send({"event": "settings", "settings": s})
    return s


@app.websocket("/ws")
async def ws(sock: WebSocket):
    if not session_ok(sock.query_params.get("token")):
        await sock.close(code=4401)
        return
    await sock.accept()
    HUB.clients.add(sock)
    try:
        while True:
            await sock.receive_text()  # keep-alive pings from the browser
    except WebSocketDisconnect:
        HUB.clients.discard(sock)
