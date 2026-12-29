#!/usr/bin/env python3
"""J4M standby refiller — the fleet rebuilds its own spare edge.

Stage 8 made rotation automatic: when the Iran eye and the edge
heartbeats agree an edge is blocked, the core moves the segment's
permanent links onto its live standby, and nobody has to be awake
for it. But rotation consumes the standby. After it fires, the
segment runs with no spare — one more block and there is nowhere
left to rotate to. Filling that empty slot used to be a human's
job (buy a box, harden it, install the relay, register it). This
daemon is that job, codified.

It lives on the old droplet, next to the operator's other API
clients, and every five minutes it asks the core — through the
read-only fleet helper on the core box, reached over the droplet's
own Tailscale bridge — how the fleet looks. A segment that has an
active edge but no live standby, continuously for longer than the
grace window, is a segment one block away from downtime: the
refiller provisions a replacement standby on DigitalOcean, sets
it up exactly like the production edges (edge/provision_edge.sh),
opens the core's firewall to it, registers it, and verifies its
heartbeat lands.

Restraint is the design, not an afterthought:

  - a grace window (10 min) rides out flaps and slow heartbeats;
  - one refill in flight at a time;
  - a per-segment cooldown (6 h) after every attempt, failed or
    not — a broken refill must not become a droplet-buying loop;
  - a global cap of 2 refills per rolling 24 h;
  - a kill switch (J4M_REFILLER_ENABLED): with it off, the daemon
    only watches and logs what it WOULD do (detect mode);
  - a failed refill stops at the failed step, logs it, and waits
    for the cooldown. Nothing retries inside the hour, and no
    failure ever touches the live edges or the assignment.

Secrets: the DigitalOcean token lives only in this daemon's env
file on the droplet (mode 600). The fleet edge credential is
fetched from the core box over the SSH bridge into a staging file
in a private directory, carried to the new box as a file, and
shredded on both ends; it is never printed and never logged. The
panel token never leaves the core box at all — the fleet helper
reads and uses it there.

Standard library only.
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

SEGMENTS = ("green", "yellow")

# Region -> the city word edge names are built from.
REGION_CITY = {"fra1": "frankfurt", "ams3": "amsterdam"}
DROPLET_SIZE = "s-1vcpu-1gb-intel"
DROPLET_IMAGE = "ubuntu-24-04-x64"
DROPLET_TAGS = ["j4m", "edge"]
# The public ports every edge is registered with (the core renders
# user configs against these; the doors live behind them).
EDGE_PORTS = {"vless_port": 443, "hysteria2_port": 443, "tuic_port": 8443}
# The core-box firewall openings a new edge needs, mirroring the
# rules the existing edges were given by hand.
CORE_UFW_PORTS = ((443, "tcp"), (443, "udp"), (8443, "udp"),
                  (8787, "tcp"))


def parse_env_file(path):
    """KEY=VALUE lines from an env file; missing file -> {}."""
    values = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                key, sep, val = line.partition("=")
                if sep:
                    values[key.strip()] = val.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return values


class Config:
    """The daemon's configuration: the env file first, the process
    environment on top of it (so systemd and tests can override)."""

    def __init__(self, env_file=None, environ=None):
        values = {}
        if env_file:
            values.update(parse_env_file(env_file))
        values.update(environ if environ is not None else os.environ)
        self.values = values
        home = os.path.expanduser(
            values.get("J4M_REFILLER_HOME", "~/j4m-refiller"))
        self.home = home
        self.enabled = values.get(
            "J4M_REFILLER_ENABLED", "").strip().lower() in (
                "1", "true", "yes", "on")
        self.do_token = values.get("DIGITALOCEAN_TOKEN", "").strip()
        self.do_key_ids = [
            int(x) for x in values.get(
                "J4M_REFILLER_DO_KEY_IDS", "").replace(" ", "").split(",")
            if x
        ]
        self.core_public_host = values.get(
            "J4M_REFILLER_CORE_PUBLIC_HOST", "").strip()
        self.core_tailnet_host = values.get(
            "J4M_REFILLER_CORE_TAILNET_HOST", "").strip()
        self.core_ssh_key = os.path.expanduser(values.get(
            "J4M_REFILLER_CORE_SSH_KEY", "~/.ssh/core_from_droplet"))
        self.core_socks = values.get(
            "J4M_REFILLER_CORE_SOCKS", "127.0.0.1:1055")
        self.helper_path = values.get(
            "J4M_REFILLER_HELPER_PATH",
            "/home/amir/j4m/app/refiller/fleet_helper.py")
        self.core_env_file = values.get(
            "J4M_REFILLER_CORE_ENV_FILE", "/home/amir/j4m/env/core.env")
        self.refiller_key = os.path.expanduser(values.get(
            "J4M_REFILLER_KEY", os.path.join(home, "id_ed25519")))
        self.known_hosts_core = os.path.join(home, "known_hosts_core")
        self.known_hosts_new = os.path.join(home, "known_hosts_new")
        self.state_path = os.path.join(home, "state.json")
        self.log_path = os.path.join(home, "refiller.log")
        self.staging_dir = os.path.join(home, "staging")
        here = os.path.dirname(os.path.abspath(__file__))
        self.provision_script = values.get(
            "J4M_REFILLER_PROVISION_SCRIPT",
            self._first_existing(
                os.path.join(here, "provision_edge.sh"),
                os.path.join(here, "..", "edge", "provision_edge.sh")))
        self.edge_py = values.get(
            "J4M_REFILLER_EDGE_PY",
            self._first_existing(
                os.path.join(here, "j4m_edge.py"),
                os.path.join(here, "..", "edge", "j4m_edge.py")))
        self.poll_seconds = float(values.get(
            "J4M_REFILLER_POLL_SECONDS", "300"))
        self.grace_seconds = float(values.get(
            "J4M_REFILLER_GRACE_SECONDS", "600"))
        self.cooldown_seconds = float(values.get(
            "J4M_REFILLER_COOLDOWN_SECONDS", "21600"))
        self.daily_cap = int(values.get("J4M_REFILLER_DAILY_CAP", "2"))
        self.daily_window_seconds = float(values.get(
            "J4M_REFILLER_DAILY_WINDOW_SECONDS", "86400"))
        self.verify_seconds = float(values.get(
            "J4M_REFILLER_VERIFY_SECONDS", "180"))
        self.droplet_timeout_seconds = float(values.get(
            "J4M_REFILLER_DROPLET_TIMEOUT_SECONDS", "300"))

    @staticmethod
    def _first_existing(*paths):
        for path in paths:
            if os.path.exists(path):
                return path
        return paths[0]


class Logger:
    """One timestamped line per decision, to stdout (the journal,
    under systemd) and to the daemon's own log file."""

    def __init__(self, path=None, stream=None):
        self.path = path
        self.stream = stream if stream is not None else sys.stdout

    def __call__(self, msg):
        line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
        print(line, file=self.stream, flush=True)
        if self.path:
            try:
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError:
                pass


class StateStore:
    """The daemon's memory across cycles and restarts: when each
    segment's standby was first missed, when refills were started
    (the cooldown and the daily cap read this), and whether a refill
    is in flight."""

    def __init__(self, path):
        self.path = path
        self.data = {"segments": {}, "refill_history": [],
                     "in_flight": None}
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                self.data.update(loaded)
        except (OSError, ValueError):
            pass

    def segment(self, name):
        return self.data["segments"].setdefault(
            name, {"missing_since": None, "last_refill_started": None})

    def save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=1, sort_keys=True)
        os.replace(tmp, self.path)


def run(cmd, input_text=None, timeout=120):
    """Run a command, return (returncode, stdout, stderr). Never
    raises for a non-zero exit; raises only on timeout/spawn errors,
    which callers treat as a failed step."""
    proc = subprocess.run(
        cmd, input=input_text, capture_output=True, text=True,
        timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


class SshTransport:
    """How the daemon reaches its two kinds of target: the core box
    (through this droplet's own Tailscale bridge, as the operator)
    and a brand-new droplet (directly, as root, with the refiller's
    dedicated key)."""

    def __init__(self, config):
        self.config = config

    def core_ssh(self, remote_cmd, input_text=None, timeout=120):
        cfg = self.config
        cmd = [
            "ssh",
            "-o", f"ProxyCommand=nc -x {cfg.core_socks} %h %p",
            "-o", f"UserKnownHostsFile={cfg.known_hosts_core}",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=20",
            "-i", cfg.core_ssh_key,
            f"amir@{cfg.core_tailnet_host}",
            remote_cmd,
        ]
        return run(cmd, input_text=input_text, timeout=timeout)

    def new_ssh(self, ip, remote_cmd, input_text=None, timeout=120):
        cfg = self.config
        cmd = [
            "ssh",
            "-o", f"UserKnownHostsFile={cfg.known_hosts_new}",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=20",
            "-i", cfg.refiller_key,
            f"root@{ip}",
            remote_cmd,
        ]
        return run(cmd, input_text=input_text, timeout=timeout)

    def new_scp(self, local_path, ip, remote_path, timeout=120):
        cfg = self.config
        cmd = [
            "scp",
            "-o", f"UserKnownHostsFile={cfg.known_hosts_new}",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=20",
            "-i", cfg.refiller_key,
            local_path,
            f"root@{ip}:{remote_path}",
        ]
        return run(cmd, timeout=timeout)


class FleetFeed:
    """The fleet's state, fetched fresh each cycle through the
    helper on the core box. Returns the admin API's fleet view:
    edges, assignments, recent detection events."""

    def __init__(self, transport, config):
        self.transport = transport
        self.config = config

    def fetch(self):
        code, out, err = self.transport.core_ssh(
            f"python3 {self.config.helper_path} state", timeout=60)
        if code != 0:
            raise RuntimeError(
                f"fleet helper failed (rc={code}): {err.strip()[:200]}")
        answer = json.loads(out)
        if answer.get("status") != 200:
            raise RuntimeError(
                f"fleet view refused: status {answer.get('status')}")
        return answer["body"]


class DigitalOcean:
    """The few DigitalOcean API calls the refill needs, over the
    daemon's own token. Nothing else at the provider is touched."""

    API = "https://api.digitalocean.com/v2"

    def __init__(self, token):
        self.token = token

    def _call(self, method, path, body=None):
        data = None
        headers = {"Authorization": f"Bearer {self.token}"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            self.API + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, {"message": raw[:200]}

    def list_droplets(self):
        code, obj = self._call("GET", "/droplets?per_page=100")
        if code != 200:
            raise RuntimeError(f"droplet list failed: HTTP {code}")
        return obj.get("droplets", [])

    def create_droplet(self, payload):
        return self._call("POST", "/droplets", payload)

    def get_droplet(self, droplet_id):
        code, obj = self._call("GET", f"/droplets/{droplet_id}")
        if code != 200:
            raise RuntimeError(f"droplet read failed: HTTP {code}")
        return obj["droplet"]


class Executor:
    """The refill's hands: firewall, credential staging, the new
    box's setup, registration, verification. Each method is one
    named step; a failure raises with the step in the message and
    the refill stops there."""

    def __init__(self, config, transport, feed):
        self.config = config
        self.transport = transport
        self.feed = feed

    def add_core_ufw(self, ip):
        for port, proto in CORE_UFW_PORTS:
            code, out, err = self.transport.core_ssh(
                f"sudo -n ufw allow from {ip} to any port {port}"
                f" proto {proto}",
                timeout=60)
            if code != 0:
                raise RuntimeError(
                    f"step ufw ({port}/{proto}): rc={code}"
                    f" {err.strip()[:160]}")

    def fetch_edge_token(self):
        """The fleet edge credential, off the core box and into a
        private staging file on this droplet. Its value passes only
        through this process's memory and that file — never a log,
        never a command line. Returns the staging path; the caller
        shreds it."""
        cfg = self.config
        code, out, err = self.transport.core_ssh(
            f"sed -n 's/^J4M_CORE_EDGE_TOKEN=//p' {cfg.core_env_file}",
            timeout=60)
        token = out.strip()
        if code != 0 or not token:
            raise RuntimeError("step edge-token: fetch from core failed")
        os.makedirs(cfg.staging_dir, mode=0o700, exist_ok=True)
        path = os.path.join(cfg.staging_dir, "edge-token")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token + "\n")
        return path

    @staticmethod
    def shred(path):
        try:
            size = os.path.getsize(path)
            with open(path, "r+b") as fh:
                fh.write(b"\0" * size)
                fh.flush()
                os.fsync(fh.fileno())
            os.unlink(path)
        except OSError:
            pass

    def provision(self, ip, edge_name, token_path):
        cfg = self.config
        deadline = time.time() + 300
        while True:
            try:
                code, _, _ = self.transport.new_ssh(ip, "true", timeout=30)
                if code == 0:
                    break
            except Exception:
                pass
            if time.time() > deadline:
                raise RuntimeError("step ssh-wait: new box never answered")
            time.sleep(10)
        for local, remote in (
                (cfg.edge_py, "/root/j4m_edge.py"),
                (cfg.provision_script, "/root/provision_edge.sh"),
                (token_path, "/root/.edge-token")):
            code, out, err = self.transport.new_scp(local, ip, remote)
            if code != 0:
                raise RuntimeError(
                    f"step scp ({os.path.basename(local)}): rc={code}"
                    f" {err.strip()[:160]}")
        code, out, err = self.transport.new_ssh(
            ip,
            f"bash /root/provision_edge.sh --name {edge_name}"
            f" --target-host {cfg.core_public_host}"
            f" --token-file /root/.edge-token",
            timeout=900)
        if code != 0:
            tail = (out + err).strip().splitlines()[-3:]
            raise RuntimeError(
                f"step provision: rc={code} {' | '.join(tail)[:240]}")

    def register(self, edge_name, ip, segment):
        body = {"name": edge_name, "host": ip, "segment": segment,
                "role": "standby", **EDGE_PORTS}
        code, out, err = self.transport.core_ssh(
            f"python3 {self.config.helper_path} register",
            input_text=json.dumps(body), timeout=60)
        if code != 0:
            raise RuntimeError(
                f"step register: rc={code} {err.strip()[:160]}"
                f" {out.strip()[:160]}")

    def verify(self, edge_name):
        deadline = time.time() + self.config.verify_seconds
        while True:
            fleet = self.feed.fetch()
            for edge in fleet.get("edges", []):
                if edge.get("name") == edge_name:
                    if edge.get("alive") and edge.get("last_target_ok"):
                        return True
                    break
            if time.time() > deadline:
                return False
            time.sleep(15)


def next_web_name(droplets):
    """web-NN, one past the highest web-* droplet at the provider."""
    highest = 0
    for droplet in droplets:
        name = droplet.get("name", "")
        if name.startswith("web-") and name[4:].isdigit():
            highest = max(highest, int(name[4:]))
    return f"web-{highest + 1:02d}"


def next_edge_name(edges, city):
    """<city>-<n>, one past the highest edge of that city."""
    highest = 0
    prefix = city + "-"
    for edge in edges:
        name = edge.get("name", "")
        if name.startswith(prefix) and name[len(prefix):].isdigit():
            highest = max(highest, int(name[len(prefix):]))
    return f"{city}-{highest + 1}"


class Refiller:
    """The watch-and-refill cycle. Every external effect goes
    through the feed, the provider client or the executor, so the
    decision logic is fully testable with fakes."""

    def __init__(self, config, feed, provider, executor, store,
                 log, clock=time.time):
        self.config = config
        self.feed = feed
        self.provider = provider
        self.executor = executor
        self.store = store
        self.log = log
        self.clock = clock

    # -- assessment -------------------------------------------------

    @staticmethod
    def assess(fleet, segment):
        """(considered, has_active, has_live_standby) for a segment.
        A segment the fleet does not know at all — no assignment, no
        edge rows — is not considered: it rides on another segment's
        edge by design (yellow, today) and must not trigger a
        refill of its own."""
        edges = [e for e in fleet.get("edges", [])
                 if e.get("segment") == segment]
        assigned = (fleet.get("assignments") or {}).get(segment)
        if not edges and not assigned:
            return False, False, False
        has_active = any(
            e.get("role") == "active" and e.get("status") == "active"
            for e in edges) or bool(assigned)
        has_live_standby = any(
            e.get("role") == "standby" and e.get("status") == "active"
            and e.get("alive")
            for e in edges)
        return True, has_active, has_live_standby

    def _restraints(self, segment, seg_state, now):
        """Why a due refill must wait, or None when it may go."""
        in_flight = self.store.data.get("in_flight")
        if in_flight and now - in_flight.get("started", 0) < 3600:
            return f"a refill is already in flight ({in_flight.get('segment')})"
        last = seg_state.get("last_refill_started")
        if last and now - last < self.config.cooldown_seconds:
            return (f"segment cooldown ({int(self.config.cooldown_seconds - (now - last))}s left)")
        recent = [t for t in self.store.data.get("refill_history", [])
                  if now - t < self.config.daily_window_seconds]
        if len(recent) >= self.config.daily_cap:
            return f"daily cap reached ({self.config.daily_cap} refills in 24h)"
        return None

    # -- the cycle ---------------------------------------------------

    def run_cycle(self):
        now = self.clock()
        try:
            fleet = self.feed.fetch()
        except Exception as exc:
            self.log(f"fleet state unavailable: {exc}")
            return
        for segment in SEGMENTS:
            considered, has_active, has_standby = self.assess(
                fleet, segment)
            if not considered:
                continue
            seg_state = self.store.segment(segment)
            if has_standby:
                if seg_state.get("missing_since") is not None:
                    self.log(
                        f"segment {segment}: a live standby is back;"
                        " nothing to refill")
                    seg_state["missing_since"] = None
                    self.store.save()
                else:
                    self.log(
                        f"segment {segment}: active edge and live"
                        " standby present; no refill needed")
                continue
            if not has_active:
                self.log(
                    f"segment {segment}: no active edge either;"
                    " a standby alone cannot fix that — operator's"
                    " problem, not a refill")
                continue
            if seg_state.get("missing_since") is None:
                seg_state["missing_since"] = now
                self.store.save()
                self.log(
                    f"segment {segment}: no live standby; grace"
                    f" window started ({int(self.config.grace_seconds)}s)")
                continue
            missing_for = now - seg_state["missing_since"]
            if missing_for <= self.config.grace_seconds:
                self.log(
                    f"segment {segment}: standby still missing,"
                    f" in grace ({int(self.config.grace_seconds - missing_for)}s left)")
                continue
            why = self._restraints(segment, seg_state, now)
            if why:
                self.log(
                    f"segment {segment}: refill due but held: {why}")
                continue
            if not self.config.enabled:
                self.log(
                    f"segment {segment}: DETECT — standby missing"
                    f" for {int(missing_for)}s; WOULD refill now"
                    " (kill switch off)")
                continue
            self._refill(segment, fleet, now)
            break  # one refill per cycle, by design
        self.store.save()

    # -- the refill ---------------------------------------------------

    def _refill(self, segment, fleet, now):
        cfg = self.config
        seg_state = self.store.segment(segment)
        seg_state["last_refill_started"] = now
        self.store.data.setdefault("refill_history", []).append(now)
        self.store.data["in_flight"] = {"segment": segment,
                                        "started": now}
        self.store.save()
        droplet_id = None
        ip = None
        try:
            if not cfg.do_token:
                raise RuntimeError(
                    "step provider: DIGITALOCEAN_TOKEN is not set")
            if not cfg.core_public_host:
                raise RuntimeError(
                    "step provider: J4M_REFILLER_CORE_PUBLIC_HOST"
                    " is not set")
            droplets = self.provider.list_droplets()
            web_name = next_web_name(droplets)
            region = "fra1"
            edge_name = next_edge_name(
                fleet.get("edges", []), REGION_CITY[region])
            payload = {
                "name": web_name, "region": region,
                "size": DROPLET_SIZE, "image": DROPLET_IMAGE,
                "ssh_keys": cfg.do_key_ids, "backups": False,
                "ipv6": False, "monitoring": True,
                "tags": list(DROPLET_TAGS),
            }
            code, obj = self.provider.create_droplet(payload)
            if code not in (200, 201, 202) and region == "fra1":
                self.log(
                    f"refill {segment}: {region} refused the size"
                    f" (HTTP {code}); falling back to ams3")
                region = "ams3"
                edge_name = next_edge_name(
                    fleet.get("edges", []), REGION_CITY[region])
                payload["region"] = region
                code, obj = self.provider.create_droplet(payload)
            if code not in (200, 201, 202):
                raise RuntimeError(
                    f"step provider: droplet create failed HTTP {code}"
                    f" {str(obj.get('message', ''))[:120]}")
            droplet_id = obj["droplet"]["id"]
            self.log(
                f"refill {segment}: droplet {web_name} created"
                f" (id {droplet_id}, {region}); waiting for it to"
                " come up")
            ip = self._wait_for_ip(droplet_id)
            self.log(
                f"refill {segment}: {web_name} is up; opening the"
                " core's firewall to the new edge")
            self.executor.add_core_ufw(ip)
            token_path = self.executor.fetch_edge_token()
            try:
                self.log(
                    f"refill {segment}: setting up {edge_name}"
                    " on the new box")
                self.executor.provision(ip, edge_name, token_path)
            finally:
                self.executor.shred(token_path)
            self.executor.register(edge_name, ip, segment)
            self.log(
                f"refill {segment}: {edge_name} registered as"
                f" standby; waiting for its heartbeat")
            if not self.executor.verify(edge_name):
                raise RuntimeError(
                    "step verify: no live heartbeat with target_ok"
                    f" within {int(cfg.verify_seconds)}s")
            self.log(
                f"refill {segment}: OK — {edge_name} is the new"
                f" live standby (droplet {web_name}, id {droplet_id})")
            return True
        except Exception as exc:
            self.log(
                f"refill {segment}: FAILED — {exc}; droplet"
                f" {droplet_id} left tagged for the operator;"
                " no retry before the cooldown")
            return False
        finally:
            self.store.data["in_flight"] = None
            self.store.save()

    def _wait_for_ip(self, droplet_id):
        deadline = self.clock() + self.config.droplet_timeout_seconds
        while True:
            droplet = self.provider.get_droplet(droplet_id)
            if droplet.get("status") == "active":
                for net in droplet.get("networks", {}).get("v4", []):
                    if net.get("type") == "public":
                        return net["ip_address"]
            if self.clock() > deadline:
                raise RuntimeError(
                    "step provider-wait: droplet never became active")
            time.sleep(15)


def build_refiller(config, log=None):
    transport = SshTransport(config)
    feed = FleetFeed(transport, config)
    provider = DigitalOcean(config.do_token)
    executor = Executor(config, transport, feed)
    store = StateStore(config.state_path)
    if log is None:
        log = Logger(config.log_path)
    return Refiller(config, feed, provider, executor, store, log)


def main(argv):
    env_file = None
    once = False
    args = list(argv[1:])
    while args:
        arg = args.pop(0)
        if arg == "--env" and args:
            env_file = args.pop(0)
        elif arg == "--once":
            once = True
        else:
            print(f"j4m_refiller: unknown argument {arg}",
                  file=sys.stderr)
            return 2
    config = Config(env_file)
    os.makedirs(config.home, mode=0o700, exist_ok=True)
    refiller = build_refiller(config)
    mode = "ARMED" if config.enabled else "detect"
    refiller.log(
        f"refiller started (mode: {mode}, poll"
        f" {int(config.poll_seconds)}s)")
    while True:
        try:
            refiller.run_cycle()
        except Exception as exc:  # a cycle must never kill the watch
            refiller.log(f"cycle error: {exc}")
        if once:
            return 0
        time.sleep(config.poll_seconds)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
