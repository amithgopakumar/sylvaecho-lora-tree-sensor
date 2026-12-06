"use client";

/* Devices: register the trees (node id + signing key) and the gateways (Wi-Fi MAC + broker
 * login) that the server accepts reports from. Keys and passwords are shown once, when they
 * are made; the server keeps only what it needs to check them. */

import React, { useCallback, useEffect, useState } from "react";
import * as Ic from "./icons";
import { AuthError, ago, getJSON, send, type Gateway, type NodeSummary, type Registry, type Tree } from "./lib";

type Secret = { title: string; label: string; value: string; config: string; note: string };

const MAC_RE = /^[0-9a-f]{12}$/;
const macDigits = (s: string) => s.replace(/[\s:.\-]/g, "").toLowerCase();

function copy(text: string, say: (m: string, w?: boolean) => void) {
  if (navigator.clipboard?.writeText) navigator.clipboard.writeText(text).then(() => say("Copied"), () => say("Select the text and copy it", true));
  else say("Select the text and copy it", true);
}

export default function Devices({ nodes, onClose, onAuth, onChange, say }: {
  nodes: NodeSummary[];
  onClose: () => void;
  onAuth: () => void;
  onChange: () => void;
  say: (msg: string, warn?: boolean) => void;
}) {
  const [reg, setReg] = useState<Registry | null>(null);
  const [secret, setSecret] = useState<Secret | null>(null);
  const [tf, setTf] = useState({ node: "", name: "", species: "", lat: "", lon: "" });
  const [gf, setGf] = useState({ mac: "", name: "", location: "" });
  const [err, setErr] = useState<{ t?: string; g?: string }>({});
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try { setReg(await getJSON<Registry>("/api/registry")); }
    catch (e) { if (e instanceof AuthError) onAuth(); }
  }, [onAuth]);

  useEffect(() => {
    load();
    const t = setInterval(load, 8000);
    return () => clearInterval(t);
  }, [load]);

  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") { if (secret) setSecret(null); else onClose(); } };
    addEventListener("keydown", k);
    return () => removeEventListener("keydown", k);
  }, [onClose, secret]);

  /* Run an API call, refresh, and report errors in the toast. */
  const act = async <T,>(fn: () => Promise<T>, done?: (r: T) => void) => {
    setBusy(true);
    try {
      const r = await fn();
      done?.(r);
      await load();
      onChange();
    } catch (e) {
      if (e instanceof AuthError) onAuth();
      else say(e instanceof Error ? e.message : "Request failed", true);
    } finally { setBusy(false); }
  };

  /* ---------------------------------------------------------- trees */
  const nextNode = Math.max(0, ...(reg?.trees.map((t) => t.node) ?? [0])) + 1;
  const addTree = async (e: React.FormEvent) => {
    e.preventDefault();
    const node = Number(tf.node || nextNode);
    if (!Number.isInteger(node) || node < 1 || node > 65535) return setErr({ t: "Node id is a number from 1 to 65535" });
    if (!tf.name.trim()) return setErr({ t: "Give the tree a name" });
    setErr({});
    await act(
      () => send<{ tree: Tree; key: string; config: string }>("POST", "/api/trees", {
        node, name: tf.name.trim(), species: tf.species.trim() || null,
        lat: tf.lat ? Number(tf.lat) : null, lon: tf.lon ? Number(tf.lon) : null,
      }),
      (r) => {
        setTf({ node: "", name: "", species: "", lat: "", lon: "" });
        setSecret({
          title: `${r.tree.name} registered`, label: "Signing key (64 hex digits)", value: r.key, config: r.config,
          note: `Put this key in the node with NODE_ID 0x${r.tree.node.toString(16).toUpperCase().padStart(4, "0")}. Reports from node ${r.tree.node} must be signed with it.`,
        });
      },
    );
  };
  const newKey = (t: Tree) => {
    if (!confirm(`Make a new signing key for ${t.name}? The node keeps being rejected until you flash the new key.`)) return;
    act(() => send<{ key: string; config: string }>("POST", `/api/trees/${t.node}/key`), (r) =>
      setSecret({ title: `New key for ${t.name}`, label: "Signing key (64 hex digits)", value: r.key, config: r.config, note: "The old key no longer works." }));
  };
  const toggleTree = (t: Tree) => act(() => send("PATCH", `/api/trees/${t.node}`, { active: !t.active }),
    () => say(t.active ? `${t.name} retired: its reports are now rejected` : `${t.name} restored`, t.active));
  const delTree = (t: Tree) => {
    if (!confirm(`Delete ${t.name} (node ${t.node}) and all of its reports? This cannot be undone.`)) return;
    act(() => send("DELETE", `/api/trees/${t.node}?purge=true`), () => say(`${t.name} deleted`));
  };

  /* ------------------------------------------------------- gateways */
  const addGateway = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!MAC_RE.test(macDigits(gf.mac))) return setErr({ g: "MAC address: 12 hex digits, e.g. 74:4d:bd:95:b4:68" });
    if (!gf.name.trim()) return setErr({ g: "Give the gateway a name" });
    setErr({});
    await act(
      () => send<{ gateway: Gateway; password: string; config: string }>("POST", "/api/gateways", {
        mac: gf.mac, name: gf.name.trim(), location: gf.location.trim() || null,
      }),
      (r) => {
        setGf({ mac: "", name: "", location: "" });
        setSecret({
          title: `${r.gateway.name} registered`, label: `MQTT password for ${r.gateway.id}`, value: r.password, config: r.config,
          note: reg?.broker.managed === false
            ? "This server does not manage the broker's logins (MQTT_PASSWD_FILE is not set): add the login to the broker yourself."
            : `Only this board (MAC ${r.gateway.mac}) can log in with it: the user name comes from the MAC.`,
        });
      },
    );
  };
  const newPassword = (g: Gateway) => {
    if (!confirm(`Make a new MQTT password for ${g.name}? It is disconnected until you flash the new one.`)) return;
    act(() => send<{ password: string; config: string }>("POST", `/api/gateways/${g.id}/password`), (r) =>
      setSecret({ title: `New password for ${g.name}`, label: `MQTT password for ${g.id}`, value: r.password, config: r.config, note: "The old password no longer works." }));
  };
  const toggleGateway = (g: Gateway) => act(() => send("PATCH", `/api/gateways/${g.id}`, { active: !g.active }),
    () => say(g.active ? `${g.name} revoked: its login is removed and its reports rejected` : `${g.name} restored`, g.active));
  const delGateway = (g: Gateway) => {
    if (!confirm(`Delete gateway ${g.name} (${g.mac})? Its login is removed at once.`)) return;
    act(() => send("DELETE", `/api/gateways/${g.id}`), () => say(`${g.name} deleted`));
  };

  /* --------------------------------------------------------- render */
  return (
    <div className="devices" onPointerDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="dev glass" role="dialog" aria-label="Devices">
        <div className="dev-hd">
          <div>
            <div className="t">Devices</div>
            <div className="s">
              Only registered gateways and trees are accepted.
              {reg && <> Broker <b>{reg.broker.host}:{reg.broker.port}</b> · {reg.broker.connected === null ? "MQTT off" : reg.broker.connected ? "server connected" : "server not connected"}</>}
            </div>
          </div>
          <button className="round" aria-label="Close" onClick={onClose}><Ic.Close /></button>
        </div>

        <div className="dev-cols">
          {/* -------------------------------------------- gateways */}
          <section>
            <h3><Ic.Antenna />Gateways <small>LoRa → Wi-Fi → MQTT</small></h3>
            <div className="list">
              {reg?.gateways.length === 0 && <div className="empty">No gateway yet. Register the gateway board by the MAC address its serial log prints at boot.</div>}
              {reg?.gateways.map((g) => (
                <div key={g.id} className={`row ${g.active ? "" : "off"}`}>
                  <span className={`led ${g.online ? "on" : ""}`} />
                  <div className="info">
                    <div className="n">{g.name}{!g.active && <em>revoked</em>}</div>
                    <div className="m"><code>{g.mac}</code> · {g.id}</div>
                    <div className="m">{g.online ? "online" : g.last_seen ? `last seen ${ago(Date.now() / 1000 - g.last_seen)}` : "never connected"} · {g.rx} accepted · {g.rejected} rejected{g.location ? ` · ${g.location}` : ""}</div>
                  </div>
                  <div className="acts">
                    <button disabled={busy} title="New password" aria-label="New password" onClick={() => newPassword(g)}><Ic.Key /></button>
                    <button disabled={busy} className="txt" onClick={() => toggleGateway(g)}>{g.active ? "Revoke" : "Restore"}</button>
                    <button disabled={busy} title="Delete" aria-label="Delete" onClick={() => delGateway(g)}><Ic.Trash /></button>
                  </div>
                </div>
              ))}
            </div>
            <form className="add" onSubmit={addGateway}>
              <div className="fl">Register a gateway</div>
              <input placeholder="Wi-Fi MAC, e.g. 74:4d:bd:95:b4:68" value={gf.mac} spellCheck={false} aria-label="Gateway MAC address"
                onChange={(e) => setGf({ ...gf, mac: e.target.value })} className={err.g?.startsWith("MAC") ? "bad" : ""} />
              <div className="two">
                <input placeholder="Name, e.g. Home gateway" value={gf.name} maxLength={40} aria-label="Gateway name" onChange={(e) => setGf({ ...gf, name: e.target.value })} />
                <input placeholder="Location (optional)" value={gf.location} maxLength={80} aria-label="Gateway location" onChange={(e) => setGf({ ...gf, location: e.target.value })} />
              </div>
              {err.g && <div className="err">{err.g}</div>}
              <button type="submit" disabled={busy}><Ic.Plus />Register gateway</button>
            </form>
          </section>

          {/* ----------------------------------------------- trees */}
          <section>
            <h3><Ic.Tree />Trees <small>one node per tree</small></h3>
            <div className="list">
              {reg?.trees.length === 0 && <div className="empty">No tree yet. Register a test tree to try the whole path.</div>}
              {reg?.trees.map((t) => {
                const n = nodes.find((x) => x.node === t.node);
                return (
                  <div key={t.node} className={`row ${t.active ? "" : "off"}`}>
                    <span className={`led ${n?.online ? "on" : ""}`} />
                    <div className="info">
                      <div className="n">{t.name}{t.demo && <em>demo key</em>}{!t.active && <em>retired</em>}</div>
                      <div className="m">Node {t.node} (0x{t.node.toString(16).toUpperCase().padStart(4, "0")}){t.species ? ` · ${t.species}` : ""} · key {t.key_id}</div>
                      <div className="m">{n?.reports ? `${n.reports} reports · last ${ago(n.age_s)}` : "no reports yet"}{t.lat != null && t.lon != null ? ` · ${t.lat.toFixed(4)}, ${t.lon.toFixed(4)}` : ""}</div>
                    </div>
                    <div className="acts">
                      <button disabled={busy} title="New signing key" aria-label="New signing key" onClick={() => newKey(t)}><Ic.Key /></button>
                      <button disabled={busy} className="txt" onClick={() => toggleTree(t)}>{t.active ? "Retire" : "Restore"}</button>
                      <button disabled={busy} title="Delete with its reports" aria-label="Delete" onClick={() => delTree(t)}><Ic.Trash /></button>
                    </div>
                  </div>
                );
              })}
            </div>
            <form className="add" onSubmit={addTree}>
              <div className="fl">Register a tree</div>
              <div className="two">
                <input placeholder={`Node id (${nextNode})`} inputMode="numeric" value={tf.node} aria-label="Node id" onChange={(e) => setTf({ ...tf, node: e.target.value.replace(/\D/g, "") })} />
                <input placeholder="Name, e.g. Test Tree" value={tf.name} maxLength={40} aria-label="Tree name" onChange={(e) => setTf({ ...tf, name: e.target.value })} />
              </div>
              <input placeholder="Species (optional)" value={tf.species} maxLength={60} aria-label="Species" onChange={(e) => setTf({ ...tf, species: e.target.value })} />
              <div className="two">
                <input placeholder="Latitude (optional)" inputMode="decimal" value={tf.lat} aria-label="Latitude" onChange={(e) => setTf({ ...tf, lat: e.target.value })} />
                <input placeholder="Longitude (optional)" inputMode="decimal" value={tf.lon} aria-label="Longitude" onChange={(e) => setTf({ ...tf, lon: e.target.value })} />
              </div>
              {err.t && <div className="err">{err.t}</div>}
              <button type="submit" disabled={busy}><Ic.Plus />Register tree</button>
            </form>
          </section>
        </div>

        {secret && (
          <div className="secret">
            <div className="t"><Ic.Key />{secret.title}</div>
            <div className="warn">Shown only once. Copy it now: the server cannot show it again (you can make a new one).</div>
            <label>{secret.label}</label>
            <div className="val"><code>{secret.value}</code><button aria-label="Copy" onClick={() => copy(secret.value, say)}><Ic.Copy /></button></div>
            <label>Firmware settings</label>
            <div className="val cfg"><pre>{secret.config}</pre><button aria-label="Copy settings" onClick={() => copy(secret.config, say)}><Ic.Copy /></button></div>
            <div className="s">{secret.note}</div>
            <button className="done" onClick={() => setSecret(null)}>I have saved it</button>
          </div>
        )}
      </div>
    </div>
  );
}
