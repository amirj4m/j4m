#!/usr/bin/env python3
"""J4M node agent.

Runs on a node, next to the engine (sing-box). A node is a consumer,
never an owner of truth: every 30 seconds the agent asks the core for
the node config (the active users' engine credentials plus the
segment's deployment values), renders the sing-box server config
locally, and restarts the engine only when the rendered config
actually changed and passes `sing-box check`.

Last-good law: if the core is unreachable or returns garbage, the
agent changes nothing — the engine keeps serving the config it
already runs. A core outage must never take a node down.

Heartbeat: every 60 seconds the agent POSTs /nodes/heartbeat to the
core, so the core (and later the panel) knows the node is alive.

Node-local secrets — the REALITY private key and the TLS key — are
generated on the node and read from local files; they never travel.
The core only ever holds the REALITY *public* key (for client links).

Standard library only.

Environment:
    J4M_CORE_URL            e.g. http://127.0.0.1:8787 (required)
    J4M_CORE_TOKEN          bearer token for the core API (required)
    J4M_NODE_NAME           heartbeat name (default: node-1)
    J4M_NODE_STATE_DIR      rendered config, pidfile (default: ./node-state)
    J4M_SINGBOX_BIN         sing-box binary (default: sing-box)
    J4M_REALITY_PRIVATE_KEY_FILE  file holding the REALITY private key
    J4M_TLS_CERT_FILE       TLS certificate for the Hysteria2/TUIC legs
    J4M_TLS_KEY_FILE        TLS private key for the Hysteria2/TUIC legs
    J4M_NODE_POLL_SECONDS   config poll interval (default: 30)
"""

import hashlib
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

CORE_URL = os.environ.get("J4M_CORE_URL", "").rstrip("/")
CORE_TOKEN = os.environ.get("J4M_CORE_TOKEN", "")
NODE_NAME = os.environ.get("J4M_NODE_NAME", "node-1")
STATE_DIR = os.environ.get("J4M_NODE_STATE_DIR", "./node-state")
SINGBOX_BIN = os.environ.get("J4M_SINGBOX_BIN", "sing-box")
POLL_SECONDS = int(os.environ.get("J4M_NODE_POLL_SECONDS", "30"))

CONFIG_PATH = os.path.join(STATE_DIR, "server.json")
CANDIDATE_PATH = os.path.join(STATE_DIR, "server.candidate.json")
PID_PATH = os.path.join(STATE_DIR, "singbox.pid")
SINGBOX_LOG = os.path.join(STATE_DIR, "singbox.log")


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


def render_server_config(node_cfg, reality_private_key, tls_cert, tls_key):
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
    return {
        "log": {"level": "warn", "timestamp": True},
        "inbounds": [
            {
                "type": "vless",
                "tag": "vless-in",
                "listen": "::",
                "listen_port": listen["vless_port"],
                "users": [
                    {"uuid": u["vless_uuid"], "flow": "xtls-rprx-vision"}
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
                "users": [{"password": u["hysteria2_password"]} for u in users],
                "tls": tls_udp,
            },
            {
                "type": "tuic",
                "tag": "tuic-in",
                "listen": "::",
                "listen_port": listen["tuic_port"],
                "users": [
                    {"uuid": u["tuic_uuid"], "password": u["tuic_password"]}
                    for u in users
                ],
                "congestion_control": "bbr",
                "tls": tls_udp,
            },
        ],
        "outbounds": [{"type": "direct", "tag": "direct"}],
        "route": {"final": "direct"},
    }


class Engine:
    """Owns the sing-box child process."""

    def __init__(self):
        self.proc = None
        self.config_hash = None

    def _alive(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, config_hash):
        with open(SINGBOX_LOG, "ab") as logf:
            self.proc = subprocess.Popen(
                [SINGBOX_BIN, "run", "-c", CONFIG_PATH],
                stdout=logf,
                stderr=subprocess.STDOUT,
            )
        with open(PID_PATH, "w") as f:
            f.write(str(self.proc.pid))
        self.config_hash = config_hash
        log(f"sing-box started (pid {self.proc.pid})")

    def stop(self):
        if self._alive():
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
            log("sing-box stopped")
        self.proc = None
        self.config_hash = None

    def ensure_running(self, config_hash):
        if not self._alive():
            if self.proc is not None:
                log("sing-box had exited; restarting on last-good config")
            self.start(config_hash)


def config_digest(cfg):
    blob = json.dumps(cfg, sort_keys=True).encode()
    return hashlib.sha256(blob).hexdigest()


def check_config(path):
    result = subprocess.run(
        [SINGBOX_BIN, "check", "-c", path],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result.returncode == 0, (result.stderr or result.stdout).strip()


def kill_stale_engine():
    """If a previous agent left a sing-box behind, adopt order by
    stopping it: this agent is the only manager of the engine."""
    try:
        with open(PID_PATH) as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return
    try:
        os.kill(pid, signal.SIGTERM)
        log(f"stopped stale sing-box (pid {pid}) from a previous agent run")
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

    kill_stale_engine()
    engine = Engine()

    def shutdown(signum, frame):
        log(f"signal {signum}; shutting down")
        engine.stop()
        sys.exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    log(f"node agent '{NODE_NAME}' up; core at {CORE_URL}")
    tick = 0
    while True:
        # Heartbeat every other tick: with the default 30s poll that is
        # one beat per minute.
        if tick % 2 == 0:
            try:
                core_request("POST", "/nodes/heartbeat", {"node": NODE_NAME})
            except (urllib.error.URLError, OSError) as e:
                log(f"heartbeat failed (core unreachable?): {e}")
        try:
            node_cfg = core_request("GET", "/nodes/config")
        except (urllib.error.URLError, OSError) as e:
            # Last-good law: change nothing, keep serving.
            log(f"core fetch failed; keeping last-good config: {e}")
            node_cfg = None
        if node_cfg is not None:
            if not node_cfg.get("users"):
                log("core reports no active users yet; engine stays down")
            else:
                cfg = render_server_config(
                    node_cfg, reality_private_key, tls_cert, tls_key
                )
                digest = config_digest(cfg)
                if digest != engine.config_hash or not engine._alive():
                    with open(CANDIDATE_PATH, "w") as f:
                        json.dump(cfg, f, indent=2)
                    ok, why = check_config(CANDIDATE_PATH)
                    if not ok:
                        # Never install a config the engine rejects;
                        # the running one (if any) is untouched.
                        log(f"candidate config REJECTED by sing-box check: {why}")
                    else:
                        os.replace(CANDIDATE_PATH, CONFIG_PATH)
                        if engine._alive():
                            engine.stop()
                        engine.start(digest)
                        log("new config installed and engine restarted")
                else:
                    engine.ensure_running(digest)
        tick += 1
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
