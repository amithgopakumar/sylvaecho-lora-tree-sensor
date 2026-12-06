"""
Gateway identity and broker logins.

A gateway is known by the MAC address of its Wi-Fi interface (read from the chip's
eFuse, so it comes with the board). Its MQTT user name and client id are
gw-<12 hex digits of the MAC>, e.g. gw-744dbd95b468, and its password is a random
secret the dashboard issues when the gateway is registered.

The broker's ACL (Dashboard/deploy/canopy.acl) lets a user publish only under
sylvaecho/<its own user name>/..., so the topic of every message names the gateway
that sent it and no gateway can speak for another. A MAC alone is not a secret
(anyone can copy one), which is why the password is needed as well; the reports
themselves are still signed by each tree (protocol.py).

The server keeps the registered gateways in its database and writes Mosquitto's
password file from them (MQTT_PASSWD_FILE). On the cloud server a systemd path unit
copies that file to /etc/mosquitto and reloads the broker (deploy/sync_mqtt_users.sh).

Hashes use Mosquitto's "$7$" format (PBKDF2-SHA512, 12-byte salt, 101 rounds), which
is exactly what mosquitto_passwd 2.0 writes and what every 2.x broker reads. The
round count does not matter for strength here: the passwords are 32 random characters.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import tempfile
from pathlib import Path

GW_PREFIX = "gw-"
_GW_RE = re.compile(r"^gw-[0-9a-f]{12}$")
_ROUNDS = 101
_SALT_LEN = 12


def normalize_mac(text: str) -> str:
    """'74:4D:BD:95:B4:68', '74-4d-bd-95-b4-68' or '744dbd95b468' -> '74:4d:bd:95:b4:68'."""
    h = re.sub(r"[\s:.\-]", "", text or "").lower()
    if not re.fullmatch(r"[0-9a-f]{12}", h):
        raise ValueError("a MAC address has 12 hex digits, e.g. 74:4d:bd:95:b4:68")
    if h in ("000000000000", "ffffffffffff") or int(h[:2], 16) & 1:
        raise ValueError("not a device MAC address (all zeros, broadcast or multicast)")
    return ":".join(h[i:i + 2] for i in range(0, 12, 2))


def gateway_id(mac: str) -> str:
    """MQTT user name and client id for a gateway: gw-744dbd95b468."""
    return GW_PREFIX + normalize_mac(mac).replace(":", "")


def is_gateway_id(text: str) -> bool:
    return bool(_GW_RE.match(text or ""))


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def hash_password(password: str) -> str:
    salt = os.urandom(_SALT_LEN)
    dk = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, _ROUNDS)
    return f"$7${_ROUNDS}${_b64(salt)}${_b64(dk)}"


def check_password(hashed: str, password: str) -> bool:
    """Verify a Mosquitto "$7$" (PBKDF2-SHA512) or "$6$" (salted SHA-512) hash."""
    try:
        parts = hashed.split("$")
        if parts[1] == "7":
            rounds, salt, dk = int(parts[2]), base64.b64decode(parts[3]), base64.b64decode(parts[4])
            calc = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, rounds, len(dk))
        elif parts[1] == "6":
            salt, dk = base64.b64decode(parts[2]), base64.b64decode(parts[3])
            calc = hashlib.sha512(password.encode() + salt).digest()
        else:
            return False
    except (IndexError, ValueError):
        return False
    return hmac.compare_digest(calc, dk)


def read_passwd_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if ":" in line and not line.startswith("#"):
                user, h = line.split(":", 1)
                out[user] = h.strip()
    return out


def write_passwd_file(path: Path, entries: list[tuple[str, str]]) -> bool:
    """Write user:hash lines (mode 600, atomic). Returns True when the file changed."""
    text = "".join(f"{u}:{h}\n" for u, h in entries)
    if path.exists() and path.read_text() == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".passwd-")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True
