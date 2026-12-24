"""Register devices from the server's own shell (no dashboard password needed).

    sudo -u canopy /opt/canopy/bin/canopy-admin gateway <wifi-mac> <name>
        registers the gateway (or gives it a new password) and prints only that password
    sudo -u canopy /opt/canopy/bin/canopy-admin tree <node> <name> < keyfile
        registers a tree with the 64-hex signing key read from standard input

Then: sudo systemctl restart canopy   (reloads the registry, writes the broker logins)
"""
import contextlib
import secrets
import sys
import time

sys.path.insert(0, "/opt/canopy/app/Dashboard/backend")
with contextlib.redirect_stdout(sys.stderr):
    import app
    import mqtt_logins


def gateway(mac: str, name: str) -> None:
    mac = mqtt_logins.normalize_mac(mac)
    gw = mqtt_logins.gateway_id(mac)
    password = secrets.token_urlsafe(24)
    hashed = mqtt_logins.hash_password(password)
    with app.DB_LOCK:
        if app.DB.execute("SELECT 1 FROM gateways WHERE id = ?", (gw,)).fetchone():
            app.DB.execute("UPDATE gateways SET pw_hash = ?, active = 1 WHERE id = ?", (hashed, gw))
        else:
            app.DB.execute("INSERT INTO gateways(id, mac, name, location, pw_hash, active, created) "
                           "VALUES(?, ?, ?, NULL, ?, 1, ?)", (gw, mac, name, hashed, time.time()))
        app.DB.commit()
    print(password)


def tree(node: int, name: str) -> None:
    key = bytes.fromhex(sys.stdin.readline().strip())
    if len(key) != 32:
        sys.exit("the key must be 64 hex digits")
    app.load_trees()
    if node in app.TREES:
        if app.TREES[node]["key"] == key.hex():
            print(f"node {node} is already registered with this key")
            return
        sys.exit(f"node {node} is already registered with another key")
    app.add_tree(node, name, key)
    print(f"registered: {name}, node {node}")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "gateway":
        gateway(sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 4 and sys.argv[1] == "tree":
        tree(int(sys.argv[2]), sys.argv[3])
    else:
        sys.exit(__doc__)
