#!/usr/bin/env python3
"""J4M node agent.

Runs on a node, next to the tunnel engine. A node is a consumer,
never an owner of truth: every 30 seconds the agent asks the core for
the node config (the active users' engine credentials, the segment's
deployment values, and the node's current ENGINE — stage 6), renders
the server config for that engine locally, and restarts the engine
only when the rendered config actually changed and passes that
engine's own check (`sing-box check` / `xray run -test`).

Engines (decision 4.8/4.9): sing-box is the front engine (VLESS +
Hysteria2 + TUIC); xray-core is the hot spare (VLESS+REALITY only —
the documented asymmetry). The toggle lives in the core
(POST /nodes/{id}/engine); the agent just follows it. User identities
are identical across engines, so a swap changes nothing client-side.

Last-good law: if the core is unreachable or returns garbage, the
agent changes nothing — the engine keeps serving the config it
already runs. A candidate config an engine's own check rejects is
never installed. If a freshly swapped-in engine dies on startup, the
agent rolls back to the previous engine and its last-good config
(each engine keeps its own config file, so rollback is a restart,
not a re-render). A core outage must never take a node down.

Heartbeat: every 60 seconds the agent POSTs /nodes/heartbeat to the
core — including the engine it is actually running — so the core
(and later the panel) knows the node is alive and on which engine.

Node-local secrets — the REALITY private key and the TLS key — are
generated on the node and read from local files; they never travel.
The core only ever holds the REALITY *public* key (for client links).

Standard library only.

Environment:
    J4M_CORE_URL            e.g. http://127.0.0.1:8787 (required)
    J4M_CORE_TOKEN          bearer token for the core API (required)
    J4M_NODE_NAME           heartbeat name (default: node-1)
    J4M_NODE_STATE_DIR      rendered configs, pidfiles (default: ./node-state)
    J4M_SINGBOX_BIN         sing-box binary (default: sing-box)
    J4M_XRAY_BIN            xray binary (default: xray)
    J4M_REALITY_PRIVATE_KEY_FILE  file holding the REALITY private key
    J4M_TLS_CERT_FILE       TLS certificate for the Hysteria2/TUIC legs
    J4M_TLS_KEY_FILE        TLS private key for the Hysteria2/TUIC legs
    J4M_WS_TLS_CERT_FILE    TLS certificate for the WS+TLS inbound
                            (fix 1 groundwork; the service domain's
                            real certificate. Default: the
                            J4M_TLS_CERT_FILE value)
    J4M_WS_TLS_KEY_FILE     its private key (default: J4M_TLS_KEY_FILE)
    J4M_NODE_POLL_SECONDS   config poll interval (default: 30)
"""

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
from renderers.xray_server import render_xray_server_config

CORE_URL = os.environ.get("J4M_CORE_URL", "").rstrip("/")
CORE_TOKEN = os.environ.get("J4M_CORE_TOKEN", "")
NODE_NAME = os.environ.get("J4M_NODE_NAME", "node-1")
STATE_DIR = os.environ.get("J4M_NODE_STATE_DIR", "./node-state")
SINGBOX_BIN = os.environ.get("J4M_SINGBOX_BIN", "sing-box")
XRAY_BIN = os.environ.get("J4M_XRAY_BIN", "xray")
POLL_SECONDS = int(os.environ.get("J4M_NODE_POLL_SECONDS", "30"))

ENGINE_SINGBOX = "singbox"
ENGINE_XRAY = "xray"
KNOWN_ENGINES = (ENGINE_SINGBOX, ENGINE_XRAY)


def engine_files(engine):
    """Per-engine state files. sing-box keeps the historical names
    (server.json / singbox.pid) that the deployment's stop.sh knows;
    each engine having its OWN config file is what makes rollback a
    plain restart of the previous engine."""
    if engine == ENGINE_XRAY:
        return {
            "config": os.path.join(STATE_DIR, "xray.json"),
            "candidate": os.path.join(STATE_DIR, "xray.candidate.json"),
            "pid": os.path.join(STATE_DIR, "xray.pid"),
            "log": os.path.join(STATE_DIR, "xray.log"),
        }
    return {
        "config": os.path.join(STATE_DIR, "server.json"),
        "candidate": os.path.join(STATE_DIR, "server.candidate.json"),
        "pid": os.path.join(STATE_DIR, "singbox.pid"),
        "log": os.path.join(STATE_DIR, "singbox.log"),
    }


def engine_check_cmd(engine, path):
    if engine == ENGINE_XRAY:
        return [XRAY_BIN, "run", "-test", "-c", path]
    return [SINGBOX_BIN, "check", "-c", path]


def engine_run_cmd(engine, path):
    if engine == ENGINE_XRAY:
        return [XRAY_BIN, "run", "-c", path]
    return [SINGBOX_BIN, "run", "-c", path]


_VERSION_RE = re.compile(r"\d+\.\d+\.\d+")
_version_cache = {}


def parse_engine_version(output):
    """The version out of an engine's `version` banner: sing-box
    prints 'sing-box version 1.14.12', xray prints 'Xray 26.12.22
    (...)'. Both carry exactly one dotted triple; the first one is
    the version. Returns None when there is none."""
    m = _VERSION_RE.search(output or "")
    return m.group(0) if m else None


def engine_version(engine):
    """The running engine's version, asked from its own binary once
    per agent run (a binary swap means an agent restart anyway) and
    cached. The core's update watchman compares this against the
    newest GitHub release. Any failure reads as 'unknown' — a
    missing version must never disturb the node."""
    if engine in _version_cache:
        return _version_cache[engine]
    binary = XRAY_BIN if engine == ENGINE_XRAY else SINGBOX_BIN
    version = None
    try:
        out = subprocess.run(
            [binary, "version"], capture_output=True, text=True,
            timeout=10,
        )
        version = parse_engine_version(out.stdout + out.stderr)
    except (OSError, subprocess.SubprocessError):
        version = None
    _version_cache[engine] = version
    return version


def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def read_file(path, what):
    if not path:
        raise SystemExit(f"{what} is not configured (env missing)")
    with open(path) as f:
        return f.read().strip()


def core_request(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(CORE_URL + path, data=data, method=method)
    req.add_header("Authorization", f"Bearer {CORE_TOKEN}")
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


def ws_block(node_cfg, cert_file, key_file):
    """The WS+TLS second shape (fix 1 groundwork), resolved from the
    core's node-config: a dict for the engine renderers, or None
    when the shape is off or incompletely described. The core is
    the only source of the enabled flag, the listen port, the
    service domain and the secret path; the certificate/key FILE
    PATHS are node-local (the agent's own environment) — contents
    never travel, exactly like the REALITY private key."""
    ws = node_cfg.get("ws") or {}
    if not ws.get("enabled"):
        return None
    if not ws.get("path") or not ws.get("server_name") or not ws.get("port"):
        return None
    if not cert_file or not key_file:
        return None
    return {
        "port": int(ws["port"]),
        "path": ws["path"],
        "server_name": ws["server_name"],
        "cert_file": cert_file,
        "key_file": key_file,
    }


def render_singbox_config(node_cfg, reality_private_key, tls_cert, tls_key,
                          ws=None):
    """Core node-config + node-local secrets -> sing-box server config.

    The engine binds the core's "listen" ports — the node's own doors.
    Since stage 4 those are NOT the ports in user configs: clients
    connect to the edge (the core's "edge" values), and the edge
    forwards to these. Older cores without a "listen" block fall back
    to the edge ports (the stage-3 topology).
    """
    listen = node_cfg.get("listen") or node_cfg["edge"]
    reality = node_cfg["reality"]
    users = node_cfg["users"]
    tls_udp = {
        "enabled": True,
        "alpn": ["h3"],
        "certificate_path": tls_cert,
        "key_path": tls_key,
    }
    inbounds = [
        {
            "type": "vless",
            "tag": "vless-in",
            "listen": "::",
            "listen_port": listen["vless_port"],
            "users": [
                # No "flow" key (fix 2): plain VLESS+REALITY,
                # the recipe the owner's old system proves.
                {"name": u["user_code"], "uuid": u["vless_uuid"]}
                for u in users
            ],
            "tls": {
                "enabled": True,
                "server_name": reality["server_name"],
                "reality": {
                    "enabled": True,
                    "handshake": {
                        "server": reality["server_name"],
                        "server_port": 443,
                    },
                    "private_key": reality_private_key,
                    "short_id": [reality["short_id"]],
                },
            },
        },
        {
            "type": "hysteria2",
            "tag": "hy2-in",
            "listen": "::",
            "listen_port": listen["hysteria2_port"],
            "users": [
                {"name": u["user_code"],
                 "password": u["hysteria2_password"]}
                for u in users
            ],
            "tls": tls_udp,
        },
        {
            "type": "tuic",
            "tag": "tuic-in",
            "listen": "::",
            "listen_port": listen["tuic_port"],
            "users": [
                {"name": u["user_code"], "uuid": u["tuic_uuid"],
                 "password": u["tuic_password"]}
                for u in users
            ],
            "congestion_control": "bbr",
            "tls": tls_udp,
        },
    ]
    if ws:
        # The second VLESS shape (fix 1 groundwork): WebSocket
        # inside real TLS on the service domain — same users, same
        # UUIDs, a completely different wire.
        inbounds.append(
            {
                "type": "vless",
                "tag": "vless-ws-in",
                "listen": "::",
                "listen_port": ws["port"],
                "users": [
                    {"name": u["user_code"], "uuid": u["vless_uuid"]}
                    for u in users
                ],
                "tls": {
                    "enabled": True,
                    "server_name": ws["server_name"],
                    "certificate_path": ws["cert_file"],
                    "key_path": ws["key_file"],
                },
                "transport": {
                    "type": "ws",
                    "path": ws["path"],
                    "headers": {"Host": ws["server_name"]},
                },
            }
        )
    return {
        "log": {"level": "warn", "timestamp": True},
        "inbounds": inbounds,
        "outbounds": [{"type": "direct", "tag": "direct"}],
        "route": {"final": "direct"},
    }


def render_for_engine(engine, node_cfg, reality_private_key, tls_cert,
                      tls_key, ws_tls_cert="", ws_tls_key=""):
    ws = ws_block(
        node_cfg,
        ws_tls_cert or tls_cert,
        ws_tls_key or tls_key,
    )
    if engine == ENGINE_XRAY:
        listen = node_cfg.get("listen") or node_cfg["edge"]
        return render_xray_server_config(
            node_cfg["users"], listen, node_cfg["reality"],
            reality_private_key, ws=ws,
        )
    return render_singbox_config(
        node_cfg, reality_private_key, tls_cert, tls_key, ws=ws
    )


def config_digest(engine, cfg):
    blob = json.dumps({"engine": engine, "config": cfg}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def check_config(engine, path):
    try:
        result = subprocess.run(
            engine_check_cmd(engine, path),
            capture_output=True,
            text=True,
            timeout=30,
        )
    except OSError as e:
        return False, f"cannot run the {engine} checker: {e}"
    return result.returncode == 0, (result.stderr or result.stdout).strip()


class EngineProcess:
    """Owns the child process of whichever engine is currently active."""

    def __init__(self):
        self.name = None
        self.proc = None
        self.digest = None

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, engine, digest):
        """Start `engine` on its installed config file. Returns True
        when the process was spawned (immediate-death detection is the
        caller's job), False when the binary could not be run at all."""
        files = engine_files(engine)
        try:
            with open(files["log"], "ab") as logf:
                proc = subprocess.Popen(
                    engine_run_cmd(engine, files["config"]),
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                )
        except OSError as e:
            log(f"cannot start {engine}: {e}")
            return False
        self.name = engine
        self.proc = proc
        self.digest = digest
        with open(files["pid"], "w") as f:
            f.write(str(proc.pid))
        log(f"{engine} started (pid {proc.pid})")
        return True

    def stop(self):
        if self.alive():
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
            log(f"{self.name} stopped")
        self.proc = None
        self.name = None
        self.digest = None


def try_install(manager, engine, cfg, digest):
    """Validate and install a candidate config, swapping engines if
    needed. On any failure the currently running engine (if any) is
    left serving its last-good config; a new engine that dies on
    startup rolls back to the previous engine."""
    files = engine_files(engine)
    with open(files["candidate"], "w") as f:
        json.dump(cfg, f, indent=2)
    ok, why = check_config(engine, files["candidate"])
    if not ok:
        # Never install a config the engine itself rejects; the
        # running one (if any) is untouched.
        log(f"candidate {engine} config REJECTED by its check: {why}")
        return False
    # Keep the outgoing config as this engine's last-good, so a
    # rollback restarts what actually ran, not what replaced it.
    if os.path.exists(files["config"]):
        with open(files["config"], "rb") as src, open(
            files["config"] + ".lastgood", "wb"
        ) as dst:
            dst.write(src.read())
    os.replace(files["candidate"], files["config"])

    previous = None
    if manager.name is not None:
        previous = (manager.name, manager.digest)
    if manager.alive() or manager.proc is not None:
        manager.stop()
    if not manager.start(engine, digest):
        _rollback(manager, previous)
        return False
    # Give the new engine a moment to die loudly if it is going to.
    time.sleep(1.5)
    if not manager.alive():
        log(f"{engine} died immediately after start; rolling back")
        manager.stop()
        _rollback(manager, previous)
        return False
    log(f"now serving on {engine}")
    return True


def _rollback(manager, previous):
    if previous is None:
        log("no previous engine to roll back to; node is down")
        return
    name, digest = previous
    files = engine_files(name)
    lastgood = files["config"] + ".lastgood"
    if os.path.exists(lastgood):
        with open(lastgood, "rb") as src, open(files["config"], "wb") as dst:
            dst.write(src.read())
    if not os.path.exists(files["config"]):
        log(f"no installed config for previous engine {name}; cannot roll back")
        return
    if manager.start(name, digest):
        log(f"rolled back to {name} on its last-good config")


def kill_stale_engines():
    """If a previous agent left an engine behind, adopt order by
    stopping it: this agent is the only manager of the engines."""
    for engine in KNOWN_ENGINES:
        try:
            with open(engine_files(engine)["pid"]) as f:
                pid = int(f.read().strip())
        except (OSError, ValueError):
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            log(f"stopped stale {engine} (pid {pid}) from a previous agent run")
            time.sleep(1)
        except OSError:
            pass


def main():
    if not CORE_URL or not CORE_TOKEN:
        raise SystemExit("J4M_CORE_URL and J4M_CORE_TOKEN are required")
    os.makedirs(STATE_DIR, exist_ok=True)
    reality_private_key = read_file(
        os.environ.get("J4M_REALITY_PRIVATE_KEY_FILE", ""),
        "J4M_REALITY_PRIVATE_KEY_FILE",
    )
    tls_cert = os.environ.get("J4M_TLS_CERT_FILE", "")
    tls_key = os.environ.get("J4M_TLS_KEY_FILE", "")
    if not tls_cert or not tls_key:
        raise SystemExit("J4M_TLS_CERT_FILE and J4M_TLS_KEY_FILE are required")
    # The WS shape's certificate (fix 1 groundwork): the service
    # domain's real cert, its own pair when the operator provides
    # one, else the node's general TLS pair.
    ws_tls_cert = os.environ.get("J4M_WS_TLS_CERT_FILE", "")
    ws_tls_key = os.environ.get("J4M_WS_TLS_KEY_FILE", "")

    kill_stale_engines()
    manager = EngineProcess()

    def shutdown(signum, frame):
        log(f"signal {signum}; shutting down")
        manager.stop()
        sys.exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    log(f"node agent '{NODE_NAME}' up; core at {CORE_URL}")
    tick = 0
    while True:
        # Heartbeat every other tick: with the default 30s poll that is
        # one beat per minute. It reports the engine actually running.
        if tick % 2 == 0:
            body = {"node": NODE_NAME}
            if manager.name:
                body["engine"] = manager.name
                version = engine_version(manager.name)
                if version:
                    body["engine_version"] = version
            try:
                core_request("POST", "/nodes/heartbeat", body)
            except (urllib.error.URLError, OSError) as e:
                log(f"heartbeat failed (core unreachable?): {e}")
        try:
            node_cfg = core_request(
                "GET",
                "/nodes/config?node=" + urllib.parse.quote(NODE_NAME),
            )
        except (urllib.error.URLError, OSError) as e:
            # Last-good law: change nothing, keep serving.
            log(f"core fetch failed; keeping last-good config: {e}")
            node_cfg = None
        if node_cfg is not None:
            engine = node_cfg.get("engine") or ENGINE_SINGBOX
            if engine not in KNOWN_ENGINES:
                # Garbage from the core must never take the node down.
                log(f"core named an unknown engine {engine!r}; keeping last-good")
            elif not node_cfg.get("users"):
                log("core reports no active users yet; engine stays down")
            else:
                cfg = render_for_engine(
                    engine, node_cfg, reality_private_key, tls_cert,
                    tls_key, ws_tls_cert, ws_tls_key,
                )
                digest = config_digest(engine, cfg)
                if manager.name == engine and manager.digest == digest:
                    if not manager.alive():
                        log(f"{engine} had exited; restarting on last-good config")
                        manager.start(engine, digest)
                else:
                    try_install(manager, engine, cfg, digest)
        tick += 1
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
