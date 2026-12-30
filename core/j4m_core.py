#!/usr/bin/env python3
"""J4M core service.

The single writer of all J4M state (design question 4: "only one door").
Users and the invite tree, the two permanent links per user, segments,
nodes, edges, costs and the event log live in one SQLite database, and
the only process allowed to write it is this one. The bot, the panel and
the node agents talk to the core through this internal HTTP API; they
never touch the data directly.

Standard library only, so it runs anywhere Python 3 does.

Environment:
    J4M_CORE_TOKEN   bearer token for the internal API (required)
    J4M_CORE_BOT_TOKEN  optional second bearer token, issued to the
                     Telegram bot so it holds a credential of its own
                     (revocable without touching the main token)
    J4M_CORE_PANEL_TOKEN  optional third bearer token, issued to the
                     admin panel (stage 7) on the same terms
    J4M_CORE_EDGE_TOKEN  optional fourth bearer token, issued to the
                     edges for their stats reports (concurrency
                     counting); one fleet credential in v1
    J4M_CORE_EYE_TOKEN   optional dedicated bearer token for the Iran
                     eye (stage 8). It authorises exactly the eye's
                     two routes, POST /eye/report and GET /eye/edges,
                     and nothing else: the eye is a phone in someone
                     else's pocket, so its credential buys the least
                     the system can sell
    J4M_DOOR_BASE_PORT / J4M_DOOR_BLOCKS  the per-user door range on
                     the edge (default: 300 blocks from 20000)
    J4M_MAX_DISTINCT_IPS  the concurrency ceiling: distinct source
                     IPs per user inside the window (default 3)
    J4M_BREACH_GRACE_SECONDS  how long over-ceiling before a breach
                     is enforced (default 300)
    J4M_STATS_WINDOW_SECONDS  the counting window (default 600)
    J4M_CORE_DB      SQLite path (default: j4m-core.db)
    J4M_CORE_HOST    bind host (default: 127.0.0.1)
    J4M_CORE_PORT    bind port (default: 8787)
    J4M_RESET_COOLDOWN_SECONDS  reset cooldown override (default: 3600)

Telegram-facing routes (stage 5; used only by the bot):

    POST /telegram/register  {"invite_token", "telegram_id",
                            "display_name"} — register via a live
                            invite exactly like /register, and bind
                            the Telegram account to the new user.
                            One Telegram account binds to exactly one
                            user: a second bind attempt is a 409.
    GET  /telegram/users/{telegram_id} — the bound user's full state
                            (user row + both live links), or 404.
    GET  /telegram/users/{telegram_id}/delivery — the bound user's
                            CURRENT rendered config links (the very
                            bundle /sub/ serves right now), their
                            subscription token, and every live edge
                            host (stage 9, sub-delivery fix): the
                            bot delivers configs inside the chat, a
                            channel no edge outage can close, and
                            spells the same subscription URL on each
                            edge's address, so an update never has
                            to travel the one dead path again.
    GET  /telegram/users/{telegram_id}/eye-token — the Iran eye's
                            shared token, handed to a BOUND user only
                            (404 when unbound, like every telegram
                            route). The public eye build ships with
                            no token inside it; its owner fetches the
                            token here, through the bot, and pastes it
                            into the app once (stage 9, public eye
                            release). The token itself stays what it
                            was: a credential for the eye's two routes
                            and nothing else.

Two zones (stage 6.5; design §۴.۱۳ — the owner's decision of
28 Dec 2026): every user carries a segment label, "green" or
"yellow". GREEN is the invite tree under the roots the owner mints
by hand. YELLOW is the tree under the PUBLIC ROOT: a stranger who
finds the bot's public address (a promoter posts the bot address,
not an invite link) walks in with no invite and becomes a child of
the public root, in a segment treated as potentially dangerous —
first to burn, and a burn there never reaches green.

The zone is INHERITED, not door-based (the owner's correction of
28 Dec 2026, 20:03): a user registered through an invite takes
their PARENT's segment, at any depth. Yellow is a full tree —
parents, branches, invite chains, fully traceable — identical in
structure to green; the only difference between the zones is their
root (manual roots are green, the public root is yellow). Moving a
user between zones is a later mechanism, deliberately not built.

    POST /admin/public-root  {"display_name"} — create the public
                            root, once. Idempotent: if it already
                            exists, the existing one is returned.
    POST /telegram/register-walkin  {"telegram_id", "display_name"}
                            — bind a Telegram account as a walk-in:
                            a child of the public root, segment
                            yellow. 409 if the account is already
                            bound; 503 while no public root exists
                            (the public door is closed).

    Every user dict the API returns carries "segment" (and roots
    carry "is_public_root"), so the bot, the panel and the state
    endpoints all see the zone without a second lookup.

Deployment values (what a rendered config points at — supplied by the
operator, never committed; the defaults below are documentation
placeholders, not live values):

    J4M_EDGE_HOST            edge hostname clients connect to
    J4M_EDGE_VLESS_PORT      (default: 443)
    J4M_EDGE_HYSTERIA2_PORT  (default: 443)
    J4M_EDGE_TUIC_PORT       (default: 8443)
    J4M_EDGE_TLS_SERVER_NAME TLS name of the UDP legs (default: edge host)
    J4M_EDGE_ALLOW_INSECURE  "1" while the edge serves a self-signed cert
    J4M_EDGE_YELLOW_*        the same six values for the YELLOW zone
                            (stage 6.5). Each one falls back to its
                            J4M_EDGE_* counterpart when unset, so both
                            zones share one edge until the operator
                            points yellow at an edge of its own — a
                            config change, never a code change. (The
                            REALITY params stay shared: they belong to
                            the node behind the edge, and today one
                            node serves both zones.)
    J4M_REALITY_PUBLIC_KEY   REALITY public key of the segment
    J4M_REALITY_SHORT_ID     REALITY short id of the segment
    J4M_REALITY_SERVER_NAME  borrowed SNI (default: www.apple.com —
                            fix 3, 30 Dec 2026: the old family
                            system's proven camouflage; example.com
                            is a name no real browser visits)
    J4M_NODE_VLESS_PORT      port the node's engine actually listens on
    J4M_NODE_HYSTERIA2_PORT  for VLESS (stage 4: the edge listens on the
    J4M_NODE_TUIC_PORT       J4M_EDGE_* ports and forwards to these).
                             Each defaults to its J4M_EDGE_* counterpart,
                             which preserves the stage-3 topology where
                             the node itself was the public face.
    J4M_WS_ENABLED           "1" arms the second VLESS wire shape
                            (fix 1 groundwork, 30 Dec 2026): VLESS
                            over WebSocket inside real TLS on a
                            service domain — the old family system's
                            proven shape. Default "0": the shape
                            does not exist. Arming it takes all of
                            the three values below as well.
    J4M_WS_DOMAIN            the SERVICE domain clients connect to
                            by name (never the owner's personal
                            domain — his standing ruling). Its DNS
                            and its real TLS certificate are the
                            operator's side; the certificate lives
                            on the node, never here.
    J4M_WS_PATH              the secret WebSocket path. Operator
                            state (env only, never the repo), like
                            the old system's /ws-<random> path.
    J4M_WS_PORT              the edge-facing port clients connect
                            to on the domain (default: 8443)
    J4M_NODE_WS_PORT         the port the node's engine binds for
                            the WS inbound (default: J4M_WS_PORT)

Inventory routes (stage 4; the panel reads these in stage 7):

    POST /admin/nodes       {"name": "..."} — register a node row
    POST /admin/edges       {"node_id": 1, "address": "..."} — register
                            an edge row in front of that node
    GET  /nodes, GET /edges the inventory lists

Node-facing routes (used by node_agent, stage 3):

    GET  /nodes/config      everything a node needs to render its server
                            config: the active users' per-protocol
                            credentials and the segment's deployment
                            values. The REALITY private key is NOT here
                            — it is generated on the node and never
                            leaves it; the core only holds the public
                            half (for client links).
    POST /nodes/heartbeat   {"node": "<name>", "engine": "<engine>"}
                            — recorded as an event; the panel (stage 7)
                            will read liveness from these.

Detection and rotation routes (stage 8):

    POST /edges/heartbeat   {"edge": "<name>", "ts": ..., "target_ok":
                            bool} — the edge's pulse, on its report
                            cadence, sent even with no connections to
                            report. Liveness lands on the edge's row
                            (keyed by the name it reports under), not
                            in the event log: a pulse every minute
                            forever is state, not history.
    POST /eye/report        {"edge": "<name>", "reachable": bool,
                            "latency_ms": ..., "ts": ...,
                            "eye_id": "<id>" (optional)} — the Iran
                            eye's reachability verdict on one edge.
                            Authorised by J4M_CORE_EYE_TOKEN only.
                            An eye_id (the app's per-install
                            identity) is additionally stored per
                            (edge, eye) in eye_witness and shown
                            per eye in GET /admin/edges; the
                            edge-row aggregate — and with it every
                            verdict and rotation — is unchanged.
    GET  /eye/edges         the eye's probe list: every registered,
                            unburned edge as {name, host, tcp_port,
                            http_port}. The eye fetches it through
                            an edge's port-80 relay, so it never
                            learns this core's own address. Same
                            credential as /eye/report.
    GET  /admin/edges       every edge with its liveness, eye state,
                            verdict and role, the per-segment active
                            assignment, and node last-heartbeats.

Suspicion flags (stage 9, pulled forward at the owner's order of
29 Dec 2026): a flag is a watch marker on a user, nothing more.
The ladder is normal → flagged → revoked: flagging changes nothing
about a user's access, links or rendering — the account works
exactly as before — it only tells the operator "watch this one"
and records why. Deleting a user was considered and rejected: it
would break the tree and erase the very evidence an investigation
reads. Revocation stays the only kill switch.

    POST /admin/users/{id}/flag    {"reason": "..."} — set the flag
                            (reason required, non-empty); writes a
                            user_flagged audit event with the reason.
    POST /admin/users/{id}/unflag  clear the flag; writes a
                            user_unflagged audit event.
    GET  /admin/users       every user dict now also carries
                            flagged, flag_reason and flagged_at,
                            plus a "signals" summary (children count,
                            reset count, concurrency strikes, last
                            connection activity) for the panel's
                            flagged view, and a "usage" marker
                            (last door activity, and idle: an old
                            account that has never been used — a
                            housekeeping badge, separate from the
                            suspicion flag on purpose).

Usage accounting (stage 9, pulled forward at the owner's order of
29 Dec 2026): a user's word is not evidence — the panel shows how
many bytes each account actually consumed. The edge counts every
byte it relays per door and per direction and adds the deltas to
its stats reports; the core attributes door -> user exactly like
the connection reports and accumulates the deltas per (door,
source IP) under the Europe/Athens day of the report. The ledger
the panel reads (usage_daily) is credited only with the bytes of
sources that clear the real-traffic floor (COUNT_MIN_BYTES in
total, at least one byte back down — the same rule the ceiling
reads): scanner knocks and failed handshakes stay in the raw
accumulation and are nobody's usage. Knocking is not usage
(the owner's ruling, 29 Dec 2026). This is measurement only:
no quota, no throttle, no cutoff reads this table in v1.

    POST /edges/stats       {"edge": ..., "connections": [...],
                            "usage": [{"door": ..., "ip": ...,
                            "up": ..., "down": ..., "ts": ...}]} —
                            the "usage" half is optional; reports
                            without it (an older edge) are accepted
                            and change no usage. The "ip" in a usage
                            row attributes the bytes to their source:
                            it is what the concurrency ceiling reads
                            (see COUNT_MIN_BYTES — only real traffic
                            counts, never a bare connection). Rows
                            without it accumulate unattributed and
                            qualify nobody, for the ceiling or the
                            ledger.
    GET  /admin/users       every user dict now also carries
                            "usage_bytes": {today_up, today_down,
                            total_up, total_down} — today is the
                            Athens day; totals span all days.
    GET  /admin/stats       now also carries "usage": {today_up,
                            today_down} — the fleet's served bytes
                            for the Athens day, for the dashboard.

Engine toggle (stage 6):

    POST /nodes/{id}/engine  {"engine": "singbox"|"xray"} — set the
                            node's engine. The core itself is
                            engine-independent: this one field is all
                            that changes. The node agent renders for
                            the named engine, validates with that
                            engine's own check, and swaps processes;
                            user links, tokens and credentials never
                            change. /nodes/config reports the node's
                            engine, and subscriptions are rendered
                            from the active node's engine protocol set
                            (sing-box: vless+hysteria2+tuic; xray:
                            vless only — see renderers.model).

Subscription formats (stage 6):

    GET  /sub/{token}                  the default share-link bundle,
                            base64-encoded (what most apps import).
    GET  /sub/{token}?format=singbox   a complete sing-box client JSON.
    GET  /sub/{token}?format=clash     a mihomo/Clash YAML profile.
                            One permanent link, every standard app:
                            all formats render from the same neutral
                            model, contain only the edge endpoint, and
                            carry only the current engine's protocols.

Display names (stage 6.6; the owner's decision of 28 Dec 2026):

    Every user carries a short public code (users.user_code): five
    characters from an alphabet with no look-alikes (no 0/O, no 1/I/L),
    minted once at creation, backfilled by migration for users who
    predate it, unique across users, and exposed in every user dict
    the API returns. It is NOT a credential — it identifies a user
    the way a jersey number does. Rendered configs are named from it
    (brand + protocol + code, via the model's display_name()), and
    every /sub/ response carries a profile-title header so client
    apps name the subscription itself "J4M" instead of showing the
    raw subscription token. A user's real name appears in no config.
"""

import base64
import datetime
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.request
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
from renderers.clash import render_clash_yaml
from renderers.model import (
    DEFAULT_ENGINE,
    ENGINE_PROTOCOLS,
    ENGINES,
    EdgeEndpoint,
    RealityParams,
    UserAccess,
    WsParams,
)
from renderers.singbox_client import render_singbox_client_json
from renderers.singbox_links import render_bundle

SUBSCRIPTION_LABEL = "J4M"

# The profile-title header served on every /sub/ response (stage
# 6.6): client apps read it to name the subscription profile, in the
# de-facto standard form "base64:<base64 of the title>".
PROFILE_TITLE_HEADER = "base64:" + base64.b64encode(
    SUBSCRIPTION_LABEL.encode()
).decode()

# Short user codes (stage 6.6). The alphabet drops every look-alike
# pair — no 0/O, no 1/I/L — so a code read aloud or photographed off
# a screen is never ambiguous. Five characters over 31 symbols is
# ~28 million codes: plenty for a tree that grows person to person,
# and collisions are still checked, never assumed away.
USER_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
USER_CODE_LENGTH = 5

# The two zones (stage 6.5). Green = the invite tree; yellow = the
# public walk-in segment under the public root.
SEGMENT_GREEN = "green"
SEGMENT_YELLOW = "yellow"
SEGMENTS = (SEGMENT_GREEN, SEGMENT_YELLOW)

RESET_COOLDOWN_SECONDS = int(os.environ.get("J4M_RESET_COOLDOWN_SECONDS", "3600"))

#: The no-usage badge: a non-root account older than this with no
#: use ever seen reads as idle in the panel — registered, but never
#: used (a stray tap on an invite link, a test account, a friend
#: who never got round to it). A housekeeping marker only, computed
#: in the user list: it touches no access and is NOT the suspicion
#: flag — the flag is a human's security judgement and its page
#: stays clean of housekeeping noise.
IDLE_AFTER_SECONDS = float(
    os.environ.get("J4M_IDLE_AFTER_SECONDS", str(24 * 3600)))

# Concurrency counting (the distinct-IP ceiling, see the counting
# section of the Core class). Doors: each user gets one port in
# each of three bands — VLESS tcp, Hysteria2 udp, TUIC udp — laid
# out from DOOR_BASE_PORT in bands of DOOR_BLOCKS, so the edge can
# forward each band as one clean range to its node's port. A user
# minted by the bot works the moment they exist: no per-user edge
# change is ever needed.
DOOR_BASE_PORT = int(os.environ.get("J4M_DOOR_BASE_PORT", "20000"))
DOOR_BLOCKS = int(os.environ.get("J4M_DOOR_BLOCKS", "300"))
#: Sliding window the distinct-IP count looks at.
STATS_WINDOW_SECONDS = float(
    os.environ.get("J4M_STATS_WINDOW_SECONDS", "600"))
#: One person with their devices, in distinct source IPs.
MAX_DISTINCT_IPS = int(os.environ.get("J4M_MAX_DISTINCT_IPS", "3"))
#: How long a user must stay over the ceiling before it counts as a
#: breach — absorbs honest IP churn (Wi-Fi to mobile, a provider
#: renumbering) without absorbing sharing.
BREACH_GRACE_SECONDS = float(
    os.environ.get("J4M_BREACH_GRACE_SECONDS", "300"))
#: The real-traffic floor for the ceiling (29 Dec 2026): an IP
#: counts toward a user's distinct-IP window only when the bytes
#: the edge attributes to it on that user's doors clear this total
#: (up + down) inside the window AND at least one byte came back
#: down from the node. A bare connect moves nothing; a probe
#: payload only shouts up a port and the node never answers —
#: internet background noise on a door can no longer impersonate
#: a second household. (Before this floor, scanner noise on the
#: first doors fired a breach and rotated the credentials of the
#: linkless public root, which no real client could even be
#: using — see the notebook, stage 9.) A genuine client clears
#: the floor with
#: its handshake and first request, and real sharing traffic runs
#: orders of magnitude above it, so genuine sharing is counted
#: exactly as before. The usage ledger reads the same floor
#: (29 Dec 2026, the owner's ruling that knocking is not usage):
#: a (door, source IP) pair's bytes enter usage_daily only once
#: their Athens-day total clears the floor with at least one byte
#: back down; until then they sit in the raw per-source
#: accumulation (usage_door_ip_daily) and are nobody's usage.
COUNT_MIN_BYTES = int(os.environ.get("J4M_COUNT_MIN_BYTES", "1024"))
#: Breaches inside a week that escalate rotation into revocation.
BREACH_STRIKES_TO_REVOKE = 3

# Detection (stage 8): the edge heartbeat cadence the core expects,
# and how long without one before an edge reads as down — broken or
# silent, which is a different story from blocked (a blocked edge is
# alive and saying so; see the verdict section of the Core class).
EDGE_REPORT_INTERVAL_SECONDS = float(
    os.environ.get("J4M_EDGE_REPORT_SECONDS", "60"))
EDGE_STALE_SECONDS = float(
    os.environ.get(
        "J4M_EDGE_STALE_SECONDS", str(3 * EDGE_REPORT_INTERVAL_SECONDS)))
# The Iran eye's half of the verdict: an edge is BLOCKED when the
# eye has failed to reach it this many times in a row, spread over
# at least this long — a momentary wobble on one phone's network is
# not a block, and neither is one bad minute.
EYE_BLOCK_REPORTS = int(os.environ.get("J4M_EYE_BLOCK_REPORTS", "3"))
EYE_BLOCK_SPAN_SECONDS = float(
    os.environ.get("J4M_EYE_BLOCK_SPAN_SECONDS", "180"))
#: How long without any eye report before the eye's own silence is
#: raised as an alarm event. Silence never rotates anything by
#: itself: the eye may be dead precisely because everything is fine
#: and its battery died — or because Iran went dark, which is a
#: bigger story than one edge.
EYE_SILENCE_SECONDS = float(
    os.environ.get("J4M_EYE_SILENCE_SECONDS", "900"))
#: Rotation flap damping: at most one automatic rotation per
#: segment inside this window. A block that flaps must not churn
#: every user's rendered endpoint back and forth; the second
#: crossing inside the window is deferred and audited, not acted on.
ROTATION_COOLDOWN_SECONDS = float(
    os.environ.get("J4M_ROTATION_COOLDOWN_SECONDS", "3600"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    parent_id INTEGER REFERENCES users(id),
    display_name TEXT NOT NULL,
    telegram_id INTEGER,
    user_code TEXT,
    segment TEXT NOT NULL DEFAULT 'green',
    is_public_root INTEGER NOT NULL DEFAULT 0,
    flagged INTEGER NOT NULL DEFAULT 0,
    flag_reason TEXT,
    flagged_at REAL,
    status TEXT NOT NULL DEFAULT 'active',
    door_tcp INTEGER,
    door_hy2 INTEGER,
    door_tuic INTEGER,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
    token TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    status TEXT NOT NULL DEFAULT 'live',
    created_at REAL NOT NULL,
    revoked_at REAL
);
CREATE TABLE IF NOT EXISTS subscriptions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    status TEXT NOT NULL DEFAULT 'live',
    created_at REAL NOT NULL,
    revoked_at REAL
);
CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nodes (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    segment_id INTEGER REFERENCES segments(id),
    status TEXT NOT NULL DEFAULT 'active',
    engine TEXT NOT NULL DEFAULT 'singbox'
);
CREATE TABLE IF NOT EXISTS edges (
    id INTEGER PRIMARY KEY,
    node_id INTEGER REFERENCES nodes(id),
    address TEXT,
    status TEXT NOT NULL DEFAULT 'active'
);
CREATE TABLE IF NOT EXISTS costs (
    id INTEGER PRIMARY KEY,
    node_id INTEGER REFERENCES nodes(id),
    label TEXT,
    amount_eur REAL,
    period TEXT,
    renewal_date TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS credentials (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    vless_uuid TEXT NOT NULL,
    hysteria2_password TEXT NOT NULL,
    tuic_uuid TEXT NOT NULL,
    tuic_password TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS usage_daily (
    user_id INTEGER NOT NULL REFERENCES users(id),
    day TEXT NOT NULL,
    up_bytes INTEGER NOT NULL DEFAULT 0,
    down_bytes INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, day)
);
CREATE TABLE IF NOT EXISTS usage_door_ip_daily (
    user_id INTEGER NOT NULL REFERENCES users(id),
    door INTEGER NOT NULL,
    ip TEXT NOT NULL,
    day TEXT NOT NULL,
    up_bytes INTEGER NOT NULL DEFAULT 0,
    down_bytes INTEGER NOT NULL DEFAULT 0,
    credited_up INTEGER NOT NULL DEFAULT 0,
    credited_down INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (door, ip, day)
);
CREATE TABLE IF NOT EXISTS eye_witness (
    edge_id INTEGER NOT NULL REFERENCES edges(id),
    eye_id TEXT NOT NULL,
    reachable INTEGER,
    latency_ms REAL,
    ts REAL NOT NULL,
    PRIMARY KEY (edge_id, eye_id)
);
"""


def now():
    return time.time()


# Usage days are the operator's days (usage accounting, stage 9
# pulled forward): a byte relayed at 01:00 Athens belongs to the
# Athens date the operator will read in the panel, not to the UTC
# date. A box without tzdata falls back to UTC rather than refusing
# to start — the ledger's days shift, its bytes do not.
try:
    ATHENS_TZ = ZoneInfo("Europe/Athens")
except Exception:  # no tzdata available
    ATHENS_TZ = datetime.timezone.utc


def athens_day(ts):
    """The Europe/Athens calendar date (YYYY-MM-DD) of a Unix
    timestamp."""
    return datetime.datetime.fromtimestamp(
        ts, ATHENS_TZ).date().isoformat()


#: The engine update watchman (stage 7; the owner's decision of
#: 26 Dec 2026 puts it inside the panel's world, not in a hidden
#: cron): these are the GitHub repos whose releases matter — a new
#: sing-box or xray release can carry a REALITY fix the fleet needs.
ENGINE_REPOS = {
    "singbox": "SagerNet/sing-box",
    "xray": "XTLS/Xray-core",
}


def fetch_latest_release(repo):
    """The newest release of a GitHub repo as
    {"tag": ..., "url": ...}. Raises on any failure; the caller
    records the failure instead of crashing."""
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases/latest",
        headers={"Accept": "application/vnd.github+json",
                 "User-Agent": "j4m-core-watchman"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read())
    return {"tag": str(data.get("tag_name", "")).lstrip("v"),
            "url": data.get("html_url", "")}


def new_token():
    return secrets.token_hex(16)


def new_user_code():
    """One random user code. Uniqueness is the caller's job (the core
    checks against the users table); this is only the dice roll."""
    return "".join(
        secrets.choice(USER_CODE_ALPHABET)
        for _ in range(USER_CODE_LENGTH)
    )


class Core:
    """Owns the database. Every mutation goes through here, under one
    lock, so the single-writer law holds even with a threading server."""

    def __init__(self, db_path, release_fetcher=None):
        self.lock = threading.Lock()
        # The update watchman's one outside contact: fetch the latest
        # release of an engine's GitHub repo. Injectable so tests
        # never touch the network.
        self._release_fetcher = release_fetcher or fetch_latest_release
        self._updates = {}
        # Concurrency counting (in-memory; see the counting section):
        # door -> [(real source ip, ts)]; user id -> first-seen-
        # over-ceiling ts in the current crossing; user id -> when
        # their last breach fired (a new strike must wait until the
        # data that caused the previous one has left the window).
        # (door, ip) -> [(ts, up, down)] byte deltas: the ceiling
        # counts only IPs whose traffic clears the real-traffic
        # floor, so the byte attribution is kept per source IP,
        # not just per door.
        self._door_conns = {}
        self._door_bytes = {}
        self._over_since = {}
        self._fired_at = {}
        # Deployment values for rendered configs, from the environment.
        # The defaults are documentation placeholders, never live values.
        # (Built before the database opens because the stage-8 seed
        # reads them: the env edge becomes the first assignment.)
        env = os.environ
        self.edge = EdgeEndpoint(
            host=env.get("J4M_EDGE_HOST", "edge1.example.invalid"),
            vless_port=int(env.get("J4M_EDGE_VLESS_PORT", "443")),
            hysteria2_port=int(env.get("J4M_EDGE_HYSTERIA2_PORT", "443")),
            tuic_port=int(env.get("J4M_EDGE_TUIC_PORT", "8443")),
            tls_server_name=env.get("J4M_EDGE_TLS_SERVER_NAME", ""),
            allow_insecure=env.get("J4M_EDGE_ALLOW_INSECURE", "0") == "1",
        )
        # The yellow zone's edge endpoint (stage 6.5). Every value
        # falls back to the default (green) edge, field by field, so
        # an unset J4M_EDGE_YELLOW_* means "same edge as green" —
        # which is the test deployment today. Pointing yellow at its
        # own edge later is purely an env change.
        base = self.edge
        self.edge_yellow = EdgeEndpoint(
            host=env.get("J4M_EDGE_YELLOW_HOST", base.host),
            vless_port=int(
                env.get(
                    "J4M_EDGE_YELLOW_VLESS_PORT", str(base.vless_port)
                )
            ),
            hysteria2_port=int(
                env.get(
                    "J4M_EDGE_YELLOW_HYSTERIA2_PORT",
                    str(base.hysteria2_port),
                )
            ),
            tuic_port=int(
                env.get(
                    "J4M_EDGE_YELLOW_TUIC_PORT", str(base.tuic_port)
                )
            ),
            tls_server_name=env.get(
                "J4M_EDGE_YELLOW_TLS_SERVER_NAME", base.tls_server_name
            ),
            allow_insecure=(
                env.get(
                    "J4M_EDGE_YELLOW_ALLOW_INSECURE",
                    "1" if base.allow_insecure else "0",
                )
                == "1"
            ),
        )
        self.reality = RealityParams(
            public_key=env.get("J4M_REALITY_PUBLIC_KEY", ""),
            short_id=env.get("J4M_REALITY_SHORT_ID", ""),
            # Fix 3 (30 Dec 2026): www.apple.com — the camouflage
            # the old family system proves daily. One value feeds
            # BOTH sides (client sni= and the node render's dest +
            # serverNames arrive via /nodes/config from this same
            # field), so the two can never drift apart.
            server_name=env.get(
                "J4M_REALITY_SERVER_NAME", "www.apple.com"
            ),
        )
        # Where the node's engine actually listens. Clients never see
        # these ports: since stage 4 the edge listens on the J4M_EDGE_*
        # ports and forwards here. Default = the edge ports (stage-3
        # topology, node as its own public face).
        self.node_listen = {
            "vless_port": int(
                env.get("J4M_NODE_VLESS_PORT", str(self.edge.vless_port))
            ),
            "hysteria2_port": int(
                env.get(
                    "J4M_NODE_HYSTERIA2_PORT", str(self.edge.hysteria2_port)
                )
            ),
            "tuic_port": int(
                env.get("J4M_NODE_TUIC_PORT", str(self.edge.tuic_port))
            ),
        }
        # The WS+TLS second wire shape (fix 1 groundwork). All four
        # values are operator state from the environment; the shape
        # is ACTIVE only when the flag is on AND a domain and a
        # secret path are set — anything less and it renders
        # nothing and the node binds nothing (see _ws_active).
        self.ws_enabled = env.get("J4M_WS_ENABLED", "0") == "1"
        self.ws_domain = env.get("J4M_WS_DOMAIN", "")
        self.ws_path = env.get("J4M_WS_PATH", "")
        self.ws_port = int(env.get("J4M_WS_PORT", "8443"))
        self.node_listen["ws_port"] = int(
            env.get("J4M_NODE_WS_PORT", str(self.ws_port))
        )
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock:
            self.db.executescript(SCHEMA)
            self._migrate()
            self._seed_edge_assignments()
            self.db.commit()

    def _migrate(self):
        """Bring an older database up to the current schema.

        Stage 5 added users.telegram_id. Databases written by earlier
        stages lack the column, so add it when missing. The binding
        must be unique (one Telegram account = one user); SQLite
        cannot add a UNIQUE column after the fact, so enforce it with
        a unique index — which still allows any number of NULLs
        (users with no Telegram binding).

        Stage 6.5 added users.segment (the zone label: everyone who
        already exists is green — they all came through the tree) and
        users.is_public_root (flags the one public root).

        Stage 6.6 added users.user_code (the short public code that
        names a user's configs). Existing users are backfilled here,
        each with a fresh unique code, so the day this migration runs
        every config in the wild gains its owner's code. Like
        telegram_id, uniqueness rides on a unique index (SQLite
        cannot add a UNIQUE column to an existing table).

        Stage 9 (pulled forward) added users.flagged, flag_reason
        and flagged_at — the suspicion watch marker. Plain columns,
        default unflagged; no backfill, no data touched.
        """
        cols = [
            r["name"]
            for r in self.db.execute("PRAGMA table_info(users)")
        ]
        if "telegram_id" not in cols:
            self.db.execute(
                "ALTER TABLE users ADD COLUMN telegram_id INTEGER"
            )
        self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_telegram_id"
            " ON users(telegram_id)"
        )
        if "segment" not in cols:
            self.db.execute(
                "ALTER TABLE users ADD COLUMN segment TEXT NOT NULL"
                " DEFAULT 'green'"
            )
        if "is_public_root" not in cols:
            self.db.execute(
                "ALTER TABLE users ADD COLUMN is_public_root INTEGER"
                " NOT NULL DEFAULT 0"
            )
        # Stage 9 (pulled forward, 29 Dec 2026): the suspicion flag.
        # flagged / flag_reason / flagged_at — a watch marker only;
        # existing users all start unflagged, data untouched.
        if "flagged" not in cols:
            self.db.execute(
                "ALTER TABLE users ADD COLUMN flagged INTEGER"
                " NOT NULL DEFAULT 0"
            )
        if "flag_reason" not in cols:
            self.db.execute(
                "ALTER TABLE users ADD COLUMN flag_reason TEXT"
            )
        if "flagged_at" not in cols:
            self.db.execute(
                "ALTER TABLE users ADD COLUMN flagged_at REAL"
            )
        # The public root is the YELLOW root (owner's ruling,
        # 28 Dec 2026): stage 6.5 minted it with the default green
        # label before the ruling landed. Correct the fixture row so
        # the whole yellow tree — root included — carries one zone.
        # A no-op on fresh databases and on every later start.
        self.db.execute(
            "UPDATE users SET segment = 'yellow'"
            " WHERE is_public_root = 1 AND segment != 'yellow'"
        )
        if "user_code" not in cols:
            self.db.execute(
                "ALTER TABLE users ADD COLUMN user_code TEXT"
            )
        # Backfill: any user without a code gets one now — minted
        # users always have one, so in practice this only touches
        # rows that predate stage 6.6. Codes stay stable afterwards:
        # a code is generated exactly once per user, ever.
        used = {
            r["user_code"]
            for r in self.db.execute(
                "SELECT user_code FROM users"
                " WHERE user_code IS NOT NULL AND user_code != ''"
            )
        }
        missing = self.db.execute(
            "SELECT id FROM users"
            " WHERE user_code IS NULL OR user_code = '' ORDER BY id"
        ).fetchall()
        for r in missing:
            code = new_user_code()
            while code in used:
                code = new_user_code()
            used.add(code)
            self.db.execute(
                "UPDATE users SET user_code = ? WHERE id = ?",
                (code, r["id"]),
            )
        self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_user_code"
            " ON users(user_code)"
        )
        # Concurrency counting added the per-user doors
        # (door_tcp / door_hy2 / door_tuic): every user connects
        # through their own edge ports, so the edge's report of
        # "which source IPs used this door" is attributable without
        # the edge knowing anything about users. Existing users are
        # backfilled in id order; doors are never reused, even after
        # a revocation (see _alloc_doors).
        for col in ("door_tcp", "door_hy2", "door_tuic"):
            if col not in cols:
                self.db.execute(
                    f"ALTER TABLE users ADD COLUMN {col} INTEGER"
                )
        self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_door_tcp"
            " ON users(door_tcp)"
        )
        doorless = self.db.execute(
            "SELECT id FROM users WHERE door_tcp IS NULL ORDER BY id"
        ).fetchall()
        for r in doorless:
            doors = self._alloc_doors()
            if doors is None:
                break
            self.db.execute(
                "UPDATE users SET door_tcp = ?, door_hy2 = ?,"
                " door_tuic = ? WHERE id = ?",
                (*doors, r["id"]),
            )
        # Stage 6 added nodes.engine (the per-node engine toggle).
        node_cols = [
            r["name"]
            for r in self.db.execute("PRAGMA table_info(nodes)")
        ]
        if "engine" not in node_cols:
            self.db.execute(
                "ALTER TABLE nodes ADD COLUMN engine TEXT NOT NULL"
                " DEFAULT 'singbox'"
            )
        if "draining" not in node_cols:
            # Stage 8: a draining node keeps serving the config it
            # already rendered but is passed over for NEW renders —
            # the honest minimum of draining (no session migration).
            self.db.execute(
                "ALTER TABLE nodes ADD COLUMN draining INTEGER"
                " NOT NULL DEFAULT 0"
            )
        # Stage 8 gives edges an identity and a pulse: the name an
        # edge reports under (its J4M_EDGE_NAME), and the liveness
        # the heartbeat maintains on the row. Uniqueness of the name
        # rides on an index, like the users table's late columns —
        # NULLs (rows from the stage-4 inventory, which had no name)
        # coexist freely.
        edge_cols = [
            r["name"]
            for r in self.db.execute("PRAGMA table_info(edges)")
        ]
        if "name" not in edge_cols:
            self.db.execute("ALTER TABLE edges ADD COLUMN name TEXT")
        if "last_heartbeat" not in edge_cols:
            self.db.execute(
                "ALTER TABLE edges ADD COLUMN last_heartbeat REAL"
            )
        if "last_target_ok" not in edge_cols:
            self.db.execute(
                "ALTER TABLE edges ADD COLUMN last_target_ok INTEGER"
            )
        self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_edges_name"
            " ON edges(name)"
        )
        # The eye's witness, kept on the same row: the latest report
        # (reachable?, latency, when), the current run of consecutive
        # failures and when it began (the block verdict needs both a
        # count and a span), whether the silence alarm has already
        # fired for this quiet episode, and the verdict the state
        # machine last settled on (transitions are events; the column
        # is just the current value).
        for col, ddl in (
            ("eye_reachable", "ALTER TABLE edges ADD COLUMN"
             " eye_reachable INTEGER"),
            ("eye_latency_ms", "ALTER TABLE edges ADD COLUMN"
             " eye_latency_ms REAL"),
            ("eye_ts", "ALTER TABLE edges ADD COLUMN eye_ts REAL"),
            ("eye_fail_streak", "ALTER TABLE edges ADD COLUMN"
             " eye_fail_streak INTEGER NOT NULL DEFAULT 0"),
            ("eye_streak_start", "ALTER TABLE edges ADD COLUMN"
             " eye_streak_start REAL"),
            ("eye_silence_fired", "ALTER TABLE edges ADD COLUMN"
             " eye_silence_fired INTEGER NOT NULL DEFAULT 0"),
            ("verdict", "ALTER TABLE edges ADD COLUMN verdict TEXT"),
        ):
            if col not in edge_cols:
                self.db.execute(ddl)
        # Rotation: an edge row becomes an endpoint the core can
        # render from — host + the three public ports — plus the
        # segment it serves and its role in that segment (active,
        # standby, or burned: rotated away from, never auto-selected
        # again), and when this edge was last rotated away from
        # (the rotation cooldown is read off these timestamps).
        for col, ddl in (
            ("host", "ALTER TABLE edges ADD COLUMN host TEXT"),
            ("vless_port", "ALTER TABLE edges ADD COLUMN"
             " vless_port INTEGER"),
            ("hysteria2_port", "ALTER TABLE edges ADD COLUMN"
             " hysteria2_port INTEGER"),
            ("tuic_port", "ALTER TABLE edges ADD COLUMN"
             " tuic_port INTEGER"),
            ("segment", "ALTER TABLE edges ADD COLUMN segment TEXT"),
            ("role", "ALTER TABLE edges ADD COLUMN role TEXT"),
            ("last_rotated_at", "ALTER TABLE edges ADD COLUMN"
             " last_rotated_at REAL"),
        ):
            if col not in edge_cols:
                self.db.execute(ddl)

    # -- helpers ------------------------------------------------------
    def _event(self, kind, payload):
        self.db.execute(
            "INSERT INTO events (ts, kind, payload) VALUES (?, ?, ?)",
            (now(), kind, json.dumps(payload)),
        )

    def _mint_links(self, user_id):
        sub, inv = new_token(), new_token()
        t = now()
        self.db.execute(
            "INSERT INTO subscriptions (token, user_id, status, created_at)"
            " VALUES (?, ?, 'live', ?)",
            (sub, user_id, t),
        )
        self.db.execute(
            "INSERT INTO invites (token, owner_id, status, created_at)"
            " VALUES (?, ?, 'live', ?)",
            (inv, user_id, t),
        )
        return {"subscription": sub, "invite": inv}

    def _unique_user_code(self):
        """A user code no existing user holds. Caller holds the lock,
        so the check and the insert that follows cannot race."""
        while True:
            code = new_user_code()
            row = self.db.execute(
                "SELECT 1 FROM users WHERE user_code = ?", (code,)
            ).fetchone()
            if row is None:
                return code

    def _create_user(
        self,
        parent_id,
        display_name,
        telegram_id=None,
        segment=SEGMENT_GREEN,
        is_public_root=0,
    ):
        cur = self.db.execute(
            "INSERT INTO users (parent_id, display_name, telegram_id,"
            " user_code, segment, is_public_root, status, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'active', ?)",
            (
                parent_id,
                display_name,
                telegram_id,
                self._unique_user_code(),
                segment,
                is_public_root,
                now(),
            ),
        )
        user_id = cur.lastrowid
        doors = self._alloc_doors()
        if doors is not None:
            self.db.execute(
                "UPDATE users SET door_tcp = ?, door_hy2 = ?,"
                " door_tuic = ? WHERE id = ?",
                (*doors, user_id),
            )
        else:
            # Capacity is an operations alarm, not a user-facing
            # failure: the user is minted and renders with the
            # shared edge ports, uncounted, until an operator widens
            # the door range.
            self._event("door_capacity_exhausted",
                        {"user_id": user_id})
        self._mint_credentials(user_id)
        links = self._mint_links(user_id)
        return self._user_dict(user_id), links

    def _alloc_doors(self):
        """The next free door index, as (tcp, hy2, tuic) ports in
        the three bands, or None when the bands are full. Monotonic:
        MAX over every user ever minted, revoked included — a door
        is never reused, so a dead user's door can never wake up
        wearing a new user's name. Caller holds the lock (or is
        inside init's migration)."""
        row = self.db.execute(
            "SELECT MAX(door_tcp) AS m FROM users"
            " WHERE door_tcp IS NOT NULL"
        ).fetchone()
        k = 0 if row["m"] is None else row["m"] - DOOR_BASE_PORT + 1
        if k >= DOOR_BLOCKS:
            return None
        return (
            DOOR_BASE_PORT + k,
            DOOR_BASE_PORT + DOOR_BLOCKS + k,
            DOOR_BASE_PORT + 2 * DOOR_BLOCKS + k,
        )

    def _mint_credentials(self, user_id):
        """Per-protocol credentials, generated once at user creation and
        never rotated by a link reset — a reset changes the door (the
        subscription token), not who the user is to the engines."""
        self.db.execute(
            "INSERT INTO credentials (user_id, vless_uuid,"
            " hysteria2_password, tuic_uuid, tuic_password, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                user_id,
                str(uuid.uuid4()),
                secrets.token_urlsafe(18),
                str(uuid.uuid4()),
                secrets.token_urlsafe(18),
                now(),
            ),
        )

    def _credentials(self, user_id):
        row = self.db.execute(
            "SELECT * FROM credentials WHERE user_id = ?", (user_id,)
        ).fetchone()
        if row is None:
            # A user from a pre-stage-2 database: mint on first use.
            self._mint_credentials(user_id)
            self.db.commit()
            row = self.db.execute(
                "SELECT * FROM credentials WHERE user_id = ?", (user_id,)
            ).fetchone()
        return dict(row)

    def _user_dict(self, user_id):
        row = self.db.execute(
            "SELECT * FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        return dict(row) if row else None

    def _live_token(self, table, column, user_id):
        row = self.db.execute(
            f"SELECT token FROM {table} WHERE {column} = ? AND status = 'live'",
            (user_id,),
        ).fetchone()
        return row["token"] if row else None

    def _last_reset_ts(self, kind, user_id):
        rows = self.db.execute(
            "SELECT ts, payload FROM events WHERE kind = ? ORDER BY ts DESC",
            (kind,),
        ).fetchall()
        for r in rows:
            if json.loads(r["payload"]).get("user_id") == user_id:
                return r["ts"]
        return None

    def _seed_edge_assignments(self):
        """Stage 8's bridge from the env-configured world: the env
        edge becomes the green segment's first assigned edge row, so
        rendering — which from now on resolves the segment's
        ASSIGNED edge — produces byte-identical output until a
        rotation actually happens. Runs once: as soon as any edge
        row carries a host, registration has taken over and the env
        is never seeded again. Caller holds the lock (init)."""
        row = self.db.execute(
            "SELECT COUNT(*) AS c FROM edges WHERE host IS NOT NULL"
        ).fetchone()
        if row["c"]:
            return
        self.db.execute(
            "INSERT INTO edges (name, status, host, vless_port,"
            " hysteria2_port, tuic_port, segment, role)"
            " VALUES ('env-edge', 'active', ?, ?, ?, ?, 'green',"
            " 'active')",
            (self.edge.host, self.edge.vless_port,
             self.edge.hysteria2_port, self.edge.tuic_port),
        )
        yellow = self.edge_yellow
        if (yellow.host, yellow.vless_port, yellow.hysteria2_port,
                yellow.tuic_port) != (
                self.edge.host, self.edge.vless_port,
                self.edge.hysteria2_port, self.edge.tuic_port):
            self.db.execute(
                "INSERT INTO edges (name, status, host, vless_port,"
                " hysteria2_port, tuic_port, segment, role)"
                " VALUES ('env-edge-yellow', 'active', ?, ?, ?, ?,"
                " 'yellow', 'active')",
                (yellow.host, yellow.vless_port,
                 yellow.hysteria2_port, yellow.tuic_port),
            )

    def _assigned_edge(self, segment):
        """The edge row a segment is currently assigned to: role
        'active', status 'active', with a host to render. Caller
        holds the lock."""
        row = self.db.execute(
            "SELECT * FROM edges WHERE segment = ? AND role = 'active'"
            " AND status = 'active' AND host IS NOT NULL"
            " ORDER BY id LIMIT 1",
            (segment,),
        ).fetchone()
        return dict(row) if row else None

    def _edge_for(self, segment):
        """The client-facing edge endpoint for a zone: the segment's
        ASSIGNED edge (stage 8) when one is registered — its host
        and public ports, with the TLS fields still from the env
        endpoint, which remains the fallback when no assignment
        exists. Yellow with no assignment of its own follows
        GREEN's assignment, exactly as its env endpoint falls back
        to green's (stage 6.5): the two zones share one physical
        edge until the operator splits them, and a rotation of the
        shared edge must carry both."""
        if segment == SEGMENT_YELLOW:
            base = self.edge_yellow
        else:
            base = self.edge
        row = self._assigned_edge(segment)
        if row is None and segment == SEGMENT_YELLOW:
            row = self._assigned_edge(SEGMENT_GREEN)
        if row is None:
            return base
        return EdgeEndpoint(
            host=row["host"],
            vless_port=row["vless_port"] or base.vless_port,
            hysteria2_port=row["hysteria2_port"] or base.hysteria2_port,
            tuic_port=row["tuic_port"] or base.tuic_port,
            tls_server_name=base.tls_server_name,
            allow_insecure=base.allow_insecure,
        )

    def _access_edge(self, user):
        """The endpoint one user's config points at: their segment's
        edge host, with the ports replaced by the user's own doors
        when they have them."""
        base = self._edge_for(user.get("segment"))
        if not user.get("door_tcp"):
            return base
        return EdgeEndpoint(
            host=base.host,
            vless_port=user["door_tcp"],
            hysteria2_port=user["door_hy2"],
            tuic_port=user["door_tuic"],
            tls_server_name=base.tls_server_name,
            allow_insecure=base.allow_insecure,
        )

    def _public_root(self):
        row = self.db.execute(
            "SELECT * FROM users WHERE is_public_root = 1"
            " ORDER BY id LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    # -- operations (each returns (status_code, dict)) -----------------
    def create_root(self, display_name):
        with self.lock:
            user, links = self._create_user(None, display_name)
            self._event("root_created", {"user_id": user["id"]})
            self.db.commit()
            return 201, {"user": user, "links": links}

    def create_public_root(self, display_name):
        """The public root (stage 6.5): the one root whose children
        are the yellow walk-ins. Created once, through the admin API;
        calling again returns the existing root instead of minting a
        second one — there is exactly one public door."""
        with self.lock:
            existing = self._public_root()
            if existing is not None:
                return 200, {
                    "user": existing,
                    "links": {
                        "subscription": self._live_token(
                            "subscriptions", "user_id", existing["id"]
                        ),
                        "invite": self._live_token(
                            "invites", "owner_id", existing["id"]
                        ),
                    },
                    "created": False,
                }
            # The public root IS the yellow root (owner's ruling,
            # 28 Dec 2026): manual roots are green, this one is
            # yellow, and every descendant inherits from it.
            user, links = self._create_user(
                None,
                display_name,
                segment=SEGMENT_YELLOW,
                is_public_root=1,
            )
            self._event("public_root_created", {"user_id": user["id"]})
            self.db.commit()
            return 201, {"user": user, "links": links, "created": True}

    def _segment_of(self, user_id):
        """A user's zone, defaulting to green for a row that somehow
        predates the label. Caller holds the lock."""
        row = self.db.execute(
            "SELECT segment FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if row is None:
            return SEGMENT_GREEN
        return row["segment"] or SEGMENT_GREEN

    def register(self, invite_token, display_name):
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM invites WHERE token = ? AND status = 'live'",
                (invite_token,),
            ).fetchone()
            if row is None:
                return 400, {"error": "invalid or revoked invite"}
            parent_id = row["owner_id"]
            # The zone is inherited (owner's correction, 28 Dec
            # 2026): a child of a yellow parent is yellow, at any
            # depth — the invite door changes nothing about the zone.
            user, links = self._create_user(
                parent_id,
                display_name,
                segment=self._segment_of(parent_id),
            )
            self._event(
                "user_registered",
                {"user_id": user["id"], "parent_id": parent_id},
            )
            self.db.commit()
            return 201, {"user": user, "links": links}

    # -- Telegram binding (stage 5: the bot is the issuance surface) ---
    def _user_by_telegram(self, telegram_id):
        row = self.db.execute(
            "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
        ).fetchone()
        return dict(row) if row else None

    def telegram_register(self, invite_token, telegram_id, display_name):
        """Register via a live invite and bind a Telegram account.

        Same tree law as /register (the new user is the invite owner's
        child), plus the binding: one Telegram account maps to exactly
        one user, so an account that is already bound gets a 409 and
        no second user is minted.
        """
        with self.lock:
            existing = self._user_by_telegram(telegram_id)
            if existing is not None:
                return 409, {
                    "error": "telegram account already bound",
                    "user_id": existing["id"],
                }
            row = self.db.execute(
                "SELECT * FROM invites WHERE token = ? AND status = 'live'",
                (invite_token,),
            ).fetchone()
            if row is None:
                return 400, {"error": "invalid or revoked invite"}
            parent_id = row["owner_id"]
            # Inherited zone, exactly like /register (see there).
            user, links = self._create_user(
                parent_id,
                display_name,
                telegram_id=telegram_id,
                segment=self._segment_of(parent_id),
            )
            self._event(
                "telegram_registered",
                {
                    "user_id": user["id"],
                    "parent_id": parent_id,
                    "telegram_id": telegram_id,
                },
            )
            self.db.commit()
            return 201, {"user": user, "links": links}

    def telegram_register_walkin(self, telegram_id, display_name):
        """Register a public walk-in (stage 6.5): no invite, no real
        parent. The new user becomes a child of the public root and
        lands in the YELLOW segment — same two permanent links and
        the same rights inside its zone as any green user, but its
        traffic renders through the yellow edge endpoint, and its
        zone is the one that burns first and never touches green.

        409 when the Telegram account is already bound (to anyone,
        green or yellow); 503 while no public root exists — the
        public door opens only when the operator creates the root.
        """
        with self.lock:
            existing = self._user_by_telegram(telegram_id)
            if existing is not None:
                return 409, {
                    "error": "telegram account already bound",
                    "user_id": existing["id"],
                }
            root = self._public_root()
            if root is None or root["status"] != "active":
                return 503, {"error": "public registration is not open"}
            user, links = self._create_user(
                root["id"],
                display_name,
                telegram_id=telegram_id,
                segment=SEGMENT_YELLOW,
            )
            self._event(
                "telegram_registered_walkin",
                {
                    "user_id": user["id"],
                    "parent_id": root["id"],
                    "telegram_id": telegram_id,
                    "segment": SEGMENT_YELLOW,
                },
            )
            self.db.commit()
            return 201, {"user": user, "links": links}

    def telegram_state(self, telegram_id):
        """Full state for the user bound to a Telegram account:
        the user row plus both live links. 404 when unbound."""
        with self.lock:
            user = self._user_by_telegram(telegram_id)
            if user is None:
                return 404, {"error": "telegram account not bound"}
            return 200, {
                "user": user,
                "links": {
                    "subscription": self._live_token(
                        "subscriptions", "user_id", user["id"]
                    ),
                    "invite": self._live_token(
                        "invites", "owner_id", user["id"]
                    ),
                },
            }

    def telegram_delivery(self, telegram_id):
        """The bot's in-chat delivery payload for a bound user
        (stage 9, sub-delivery fix): their CURRENT config links,
        rendered by the very path /sub/ serves — so what the bot
        hands over in the chat is exactly what a subscription fetch
        would return this minute, against the CURRENT edge
        assignment — plus their subscription token and the ONE
        edge the subscription is spelled on: the segment's
        assigned (active) edge, the very edge the configs render
        against.

        Why this exists: a subscription URL hangs off ONE edge's
        address, and an update travels that same address. When the
        edge dies for a user, the update dies with it and rotated
        configs can never arrive (proven live, 29 Dec 2026: the
        user tapped update and got nothing, because the fetch
        itself crossed the dead edge). Telegram is a second road
        that no edge outage closes.

        One link, active edge only (Amir's rule, 29 Dec 2026):
        an earlier version of this payload carried every live
        edge host so the bot could spell the URL on each address;
        Amir rejected that the same night — a user gets exactly
        one subscription link, on the active edge. Standby edges
        are internal rotation stock and are never spelled to a
        user. 404 when the account is unbound."""
        with self.lock:
            user = self._user_by_telegram(telegram_id)
            if user is None:
                return 404, {"error": "telegram account not bound"}
            token = self._live_token(
                "subscriptions", "user_id", user["id"]
            )
            # The segment's assigned edge — the same row
            # _assigned_edge resolves for rendering, with yellow
            # following green's assignment exactly as _edge_for
            # falls back. At most one edge is ever carried.
            row = self._assigned_edge(user["segment"])
            if row is None and user["segment"] == SEGMENT_YELLOW:
                row = self._assigned_edge(SEGMENT_GREEN)
            edges = (
                [{"name": row["name"], "host": row["host"]}]
                if row
                else []
            )
        configs = []
        if token:
            # Rendered outside the lock: get_subscription takes it
            # itself. Same call, same bytes as GET /sub/{token}.
            code, payload = self.get_subscription(token, "bundle")
            if code == 200:
                bundle = base64.b64decode(payload).decode()
                configs = [
                    line for line in bundle.splitlines() if line.strip()
                ]
        return 200, {
            "user": user,
            "subscription": token,
            "configs": configs,
            "edges": edges,
        }

    def get_user(self, user_id):
        with self.lock:
            user = self._user_dict(user_id)
            if user is None:
                return 404, {"error": "no such user"}
            return 200, {"user": user}

    def get_links(self, user_id):
        with self.lock:
            if self._user_dict(user_id) is None:
                return 404, {"error": "no such user"}
            return 200, {
                "user_id": user_id,
                "links": {
                    "subscription": self._live_token(
                        "subscriptions", "user_id", user_id
                    ),
                    "invite": self._live_token("invites", "owner_id", user_id),
                },
            }

    def _ws_active(self):
        """The WS+TLS shape exists only fully dressed: the flag on,
        a service domain chosen and a secret path set. Anything less
        and neither the subscriptions nor the node config mention
        it — a half-armed shape must never render a broken link or
        a dead inbound."""
        return bool(self.ws_enabled and self.ws_domain and self.ws_path)

    def _active_engine(self):
        """The engine whose protocol set subscriptions render from:
        the first active node's engine. Draining nodes are passed
        over (stage 8): they keep serving what they already
        rendered but win no new renders. With no eligible node
        registered yet (a fresh core), the default engine —
        sing-box, the front engine — applies. Caller must hold
        the lock.
        """
        row = self.db.execute(
            "SELECT engine FROM nodes WHERE status = 'active'"
            " AND draining = 0 ORDER BY id LIMIT 1"
        ).fetchone()
        if row is not None and row["engine"] in ENGINE_PROTOCOLS:
            return row["engine"]
        return DEFAULT_ENGINE

    def get_subscription(self, token, fmt="bundle"):
        """Serve one user's config for a live subscription token, in
        the requested format ("bundle", "singbox" or "clash").

        Returns (200, text) or (404, None). The token itself is the
        credential (that is how subscription links work in every
        client app), so this is the one route without bearer auth.
        A revoked or unknown token serves nothing.

        The access model carries only the CURRENT engine's protocol
        set (stage 6): on sing-box that is all three protocols; on
        xray it is VLESS alone, because xray serves nothing else.
        """
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM subscriptions"
                " WHERE token = ? AND status = 'live'",
                (token,),
            ).fetchone()
            if row is None:
                return 404, None
            user = self._user_dict(row["user_id"])
            if user is None or user["status"] != "active":
                return 404, None
            creds = self._credentials(row["user_id"])
            access = UserAccess(
                label=SUBSCRIPTION_LABEL,
                user_code=user.get("user_code") or "",
                vless_uuid=creds["vless_uuid"],
                hysteria2_password=creds["hysteria2_password"],
                tuic_uuid=creds["tuic_uuid"],
                tuic_password=creds["tuic_password"],
                # Per-segment edge (stage 6.5): a yellow user's config
                # points at the yellow edge endpoint; green at the
                # default. Until the operator splits them, both are
                # the same edge — by env, not by code. The ports are
                # the user's own doors (concurrency counting); a user
                # minted before doors existed, or past capacity,
                # renders with the segment edge's shared ports.
                edge=self._access_edge(user),
                reality=self.reality,
                # The WS shape rides along when armed (fix 1
                # groundwork): engine-independent — both engines
                # render the inbound — so it is not part of the
                # engine protocol set, it is a second shape for
                # the VLESS leg itself.
                ws=(
                    WsParams(
                        domain=self.ws_domain,
                        path=self.ws_path,
                        port=self.ws_port,
                    )
                    if self._ws_active()
                    else None
                ),
                protocols=ENGINE_PROTOCOLS[self._active_engine()],
            )
            if fmt == "singbox":
                return 200, render_singbox_client_json(access)
            if fmt == "clash":
                return 200, render_clash_yaml(access)
            bundle = render_bundle(access)
            return 200, base64.b64encode(bundle.encode()).decode()

    def _reset(self, user_id, table, column, kind):
        with self.lock:
            if self._user_dict(user_id) is None:
                return 404, {"error": "no such user"}
            last = self._last_reset_ts(kind, user_id)
            if last is not None and now() - last < RESET_COOLDOWN_SECONDS:
                return 429, {
                    "error": "reset cooldown",
                    "retry_after_seconds": int(
                        RESET_COOLDOWN_SECONDS - (now() - last)
                    ),
                }
            old = self._live_token(table, column, user_id)
            if old is None:
                return 404, {"error": "no live token to reset"}
            self.db.execute(
                f"UPDATE {table} SET status = 'revoked', revoked_at = ?"
                " WHERE token = ?",
                (now(), old),
            )
            token = new_token()
            self.db.execute(
                f"INSERT INTO {table} (token, {column}, status, created_at)"
                " VALUES (?, ?, 'live', ?)",
                (token, user_id, now()),
            )
            self._event(kind, {"user_id": user_id})
            self.db.commit()
            key = "subscription" if table == "subscriptions" else "invite"
            return 200, {"user_id": user_id, key: token}

    def reset_subscription(self, user_id):
        # Old subscription dies instantly; exactly one live config per user.
        return self._reset(
            user_id, "subscriptions", "user_id", "subscription_reset"
        )

    def reset_invite(self, user_id):
        # Only the door changes. The tree does not: children keep their
        # parent, because parentage lives on the users table, not on the
        # invite token.
        return self._reset(user_id, "invites", "owner_id", "invite_reset")

    # -- node-facing operations ---------------------------------------
    def node_config(self, node_name=None):
        """Everything a node agent needs to render its server config.

        Users come from the credentials table (the engine identities);
        deployment values come from this process's environment — the
        same values the subscription links are rendered from, so the
        server side and the client side can never drift apart.

        The "engine" field names the node's current engine (stage 6):
        resolved from the node row matching node_name when given, else
        the active engine. The agent renders and validates for exactly
        that engine.
        """
        with self.lock:
            rows = self.db.execute(
                "SELECT c.user_id, u.user_code, c.vless_uuid,"
                " c.hysteria2_password, c.tuic_uuid, c.tuic_password"
                " FROM credentials c"
                " JOIN users u ON u.id = c.user_id"
                " WHERE u.status = 'active' ORDER BY c.user_id"
            ).fetchall()
            engine = None
            draining = False
            if node_name:
                nrow = self.db.execute(
                    "SELECT engine, draining FROM nodes"
                    " WHERE name = ?",
                    (node_name,),
                ).fetchone()
                if nrow is not None:
                    draining = bool(nrow["draining"])
                    if nrow["engine"] in ENGINE_PROTOCOLS:
                        engine = nrow["engine"]
            if engine is None:
                engine = self._active_engine()
            return 200, {
                "engine": engine,
                # The named node's own draining flag (stage 8): the
                # agent is TOLD it is draining — it keeps serving
                # this config; the core simply stops choosing it
                # for new renders.
                "draining": draining,
                "edge": {
                    "host": self.edge.host,
                    "vless_port": self.edge.vless_port,
                    "hysteria2_port": self.edge.hysteria2_port,
                    "tuic_port": self.edge.tuic_port,
                    "tls_server_name": self.edge.tls_name(),
                },
                # The ports the engine binds. Since stage 4 these are
                # the node's own doors, reachable only from its edges;
                # the "edge" block above is what clients connect to.
                "listen": dict(self.node_listen),
                "reality": {
                    "server_name": self.reality.server_name,
                    "short_id": self.reality.short_id,
                },
                # The WS+TLS shape (fix 1 groundwork): the agent
                # renders the inbound only when this says enabled.
                # The path is a shared secret of the deployment —
                # it travels this internal channel like the user
                # credentials do, and lives in the operator's env,
                # never in the repo. The certificate itself stays
                # on the node (the agent's own env names its files).
                "ws": {
                    "enabled": self._ws_active(),
                    "port": self.node_listen["ws_port"],
                    "server_name": self.ws_domain,
                    "path": self.ws_path if self._ws_active() else "",
                },
                "users": [dict(r) for r in rows],
            }

    # -- inventory: nodes and edges ------------------------------------
    def create_node(self, name, segment_id=None):
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO nodes (name, segment_id, status)"
                " VALUES (?, ?, 'active')",
                (name, segment_id),
            )
            node_id = cur.lastrowid
            self._event("node_registered", {"node_id": node_id, "name": name})
            self.db.commit()
            row = self.db.execute(
                "SELECT * FROM nodes WHERE id = ?", (node_id,)
            ).fetchone()
            return 201, {"node": dict(row)}

    def register_edge(self, node_id, address):
        with self.lock:
            node = self.db.execute(
                "SELECT id FROM nodes WHERE id = ?", (node_id,)
            ).fetchone()
            if node is None:
                return 400, {"error": "no such node"}
            cur = self.db.execute(
                "INSERT INTO edges (node_id, address, status)"
                " VALUES (?, ?, 'active')",
                (node_id, address),
            )
            edge_id = cur.lastrowid
            self._event(
                "edge_registered", {"edge_id": edge_id, "node_id": node_id}
            )
            self.db.commit()
            row = self.db.execute(
                "SELECT * FROM edges WHERE id = ?", (edge_id,)
            ).fetchone()
            return 201, {"edge": dict(row)}

    def list_nodes(self):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM nodes ORDER BY id"
            ).fetchall()
            return 200, {"nodes": [dict(r) for r in rows]}

    def list_edges(self):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM edges ORDER BY id"
            ).fetchall()
            return 200, {"edges": [dict(r) for r in rows]}

    # -- detection: edge liveness (stage 8) ---------------------------
    # The design's detection rule (notebook 4.12): a block verdict
    # needs two independent witnesses — the edge's own pulse (is it
    # alive?) and the Iran eye (can Iran reach it?). This section is
    # the pulse half. Liveness lives on the edge's row, keyed by the
    # name the edge reports under; an edge that has never been heard
    # from has no row until its first heartbeat or registration.

    def _edge_row_by_name(self, name):
        """The edge row an edge reports under, or None. Caller holds
        the lock."""
        row = self.db.execute(
            "SELECT * FROM edges WHERE name = ?", (name,)
        ).fetchone()
        return dict(row) if row else None

    def edge_heartbeat(self, name, target_ok):
        """One pulse from an edge. Creates the edge's row on first
        contact (a heartbeat is a registration of existence — the
        operator-facing inventory row, with host and role, is filled
        in through the admin API). Freshness is judged by the core's
        own clock at receipt: an edge cannot make itself look alive
        by lying about the time."""
        with self.lock:
            t = now()
            row = self._edge_row_by_name(name)
            if row is None:
                cur = self.db.execute(
                    "INSERT INTO edges (name, status, last_heartbeat,"
                    " last_target_ok) VALUES (?, 'active', ?, ?)",
                    (name, t, 1 if target_ok else 0),
                )
                edge_id = cur.lastrowid
            else:
                edge_id = row["id"]
                self.db.execute(
                    "UPDATE edges SET last_heartbeat = ?,"
                    " last_target_ok = ? WHERE id = ?",
                    (t, 1 if target_ok else 0, edge_id),
                )
            row = self._evaluate_edge(self._edge_row_by_name(name), t)
            self.db.commit()
            return 200, {"ok": True, "edge": row["name"],
                         "verdict": row["verdict"]}

    def eye_report(self, name, reachable, latency_ms=None,
                   eye_id=None):
        """One reachability report from the Iran eye about one edge.
        The eye is a witness, not a judge: it says only "from here,
        this edge answered / did not answer". The verdict — and
        anything that follows from it — is the core's. Reports about
        edges the core has never heard of are refused: a typo'd name
        on the eye must fail loudly, not silently witness nothing.

        The edge-row witness above is the aggregate the verdict
        machine reads, and it is deliberately unchanged: whichever
        eye reported last speaks for the edge, exactly as before.
        Alongside it (the real-phone fix), a report that carries an
        eye_id also lands in eye_witness, keyed by (edge, eye): one
        row per phone, holding that phone's own latest reachability
        and freshness, so a healthy eye can no longer silently
        overwrite a dead one's silence — the admin view shows every
        witness separately. Reports without an eye_id (the v1.0
        app) still count toward the aggregate, as they always did;
        they simply have no per-eye row."""
        with self.lock:
            t = now()
            row = self._edge_row_by_name(name)
            if row is None:
                return 404, {"error": "unknown edge"}
            if reachable:
                streak, streak_start = 0, None
            else:
                streak = (row.get("eye_fail_streak") or 0) + 1
                streak_start = row.get("eye_streak_start")
                if streak == 1 or streak_start is None:
                    streak_start = t
            self.db.execute(
                "UPDATE edges SET eye_reachable = ?,"
                " eye_latency_ms = ?, eye_ts = ?,"
                " eye_fail_streak = ?, eye_streak_start = ?,"
                " eye_silence_fired = 0 WHERE id = ?",
                (1 if reachable else 0, latency_ms, t, streak,
                 streak_start, row["id"]),
            )
            if eye_id:
                self.db.execute(
                    "INSERT INTO eye_witness"
                    " (edge_id, eye_id, reachable, latency_ms, ts)"
                    " VALUES (?, ?, ?, ?, ?)"
                    " ON CONFLICT (edge_id, eye_id) DO UPDATE SET"
                    " reachable = excluded.reachable,"
                    " latency_ms = excluded.latency_ms,"
                    " ts = excluded.ts",
                    (row["id"], eye_id,
                     1 if reachable else 0, latency_ms, t),
                )
            row = self._evaluate_edge(self._edge_row_by_name(name), t)
            self.db.commit()
            return 200, {"ok": True, "edge": row["name"],
                         "verdict": row["verdict"]}

    def eye_edges(self):
        """The eye's probe list (stage 8, پایه ۲): every registered
        edge the eye should witness, as bare endpoints — name, host,
        the public TCP port to knock on (the edge's VLESS port) and
        the HTTP relay port (80, where the edge fronts this core).
        An edge enters the list by being registered with a host and
        leaves it by being burned or revoked: a burned edge is gone
        for good, and asking the eye to keep knocking on it would
        only witness a corpse. A bare heartbeat row (no host yet)
        has no public face to probe and stays off the list until
        registration gives it one. The list carries no secrets and
        no core address: the eye reaches this core only through an
        edge's relay, never directly."""
        with self.lock:
            rows = self.db.execute(
                "SELECT name, host, vless_port FROM edges"
                " WHERE host IS NOT NULL AND status = 'active'"
                " AND (role IS NULL OR role != 'burned')"
                " ORDER BY id"
            ).fetchall()
            return 200, {"edges": [
                {"name": r["name"], "host": r["host"],
                 "tcp_port": r["vless_port"] or 443, "http_port": 80}
                for r in rows]}

    def _verdict_of(self, row, t):
        """The state machine's current read of one edge (stage 8).
        Caller holds the lock. States:
            unknown — never heard from;
            ok      — pulse fresh, the eye (if it reports) reaches it;
            suspect — the eye is failing, but not yet long or often
                      enough to call it a block;
            blocked — the eye has failed EYE_BLOCK_REPORTS times in
                      a row over at least EYE_BLOCK_SPAN_SECONDS
                      WHILE the pulse stayed fresh: alive, but
                      unreachable from Iran — blocked, not broken;
            down    — pulse stale past three report intervals:
                      broken or silent, which is never read as a
                      block (a dead edge cannot be "blocked", and a
                      silent eye cannot convict one either)."""
        if row.get("last_heartbeat") is None:
            return "unknown"
        if t - row["last_heartbeat"] > EDGE_STALE_SECONDS:
            return "down"
        streak = row.get("eye_fail_streak") or 0
        if streak > 0:
            start = row.get("eye_streak_start")
            if (
                streak >= EYE_BLOCK_REPORTS
                and start is not None
                and t - start >= EYE_BLOCK_SPAN_SECONDS
            ):
                return "blocked"
            return "suspect"
        return "ok"

    def _evaluate_edge(self, row, t):
        """Settle one edge's verdict at time t: record the transition
        as an audit event when the state changes, raise the
        eye-silence alarm (once per quiet episode) when a known eye
        has gone quiet, and — on a transition INTO blocked — attempt
        the rotation. Returns the fresh row. Caller holds the lock
        and commits."""
        new_verdict = self._verdict_of(row, t)
        old_verdict = row.get("verdict") or "unknown"
        if new_verdict != old_verdict:
            self.db.execute(
                "UPDATE edges SET verdict = ? WHERE id = ?",
                (new_verdict, row["id"]),
            )
            self._event("edge_verdict", {
                "edge": row.get("name"), "edge_id": row["id"],
                "from": old_verdict, "to": new_verdict,
            })
            row = {**row, "verdict": new_verdict}
            if new_verdict == "blocked":
                self._maybe_rotate(row, t)
        eye_ts = row.get("eye_ts")
        if (
            eye_ts is not None
            and t - eye_ts > EYE_SILENCE_SECONDS
            and not row.get("eye_silence_fired")
        ):
            self.db.execute(
                "UPDATE edges SET eye_silence_fired = 1 WHERE id = ?",
                (row["id"],),
            )
            self._event("eye_silent", {
                "edge": row.get("name"), "edge_id": row["id"],
                "silent_seconds": round(t - eye_ts, 1),
            })
        fresh = self.db.execute(
            "SELECT * FROM edges WHERE id = ?", (row["id"],)
        ).fetchone()
        return dict(fresh) if fresh else row

    def _maybe_rotate(self, row, t):
        """The rotation itself (stage 8), attempted the moment a
        segment's ACTIVE edge earns a blocked verdict. The segment's
        assignment moves to a registered standby for the same
        segment that is itself alive (fresh pulse — rotating onto a
        corpse is not a rescue); the blocked edge is marked burned
        and is never auto-selected again. Rendering follows the
        assignment, so every permanent link re-renders onto the new
        host on its next fetch and users migrate without knowing.

        Restraint, by design: with no live standby the core changes
        nothing and raises an urgent event instead (a rotation to
        nowhere would be worse than the block); and rotations are
        damped to one per segment per cooldown window, recorded on
        the rotated-away edge's last_rotated_at. Caller holds the
        lock and commits."""
        if row.get("role") != "active" or not row.get("segment"):
            return
        segment = row["segment"]
        standby = self.db.execute(
            "SELECT * FROM edges WHERE segment = ?"
            " AND role = 'standby' AND status = 'active'"
            " AND host IS NOT NULL AND last_heartbeat IS NOT NULL"
            " AND last_heartbeat >= ? ORDER BY id LIMIT 1",
            (segment, t - EDGE_STALE_SECONDS),
        ).fetchone()
        if standby is None:
            self._event("edge_rotation_urgent", {
                "edge": row.get("name"), "edge_id": row["id"],
                "segment": segment, "reason": "no_live_standby",
            })
            return
        last = self.db.execute(
            "SELECT MAX(last_rotated_at) AS m FROM edges"
            " WHERE segment = ?",
            (segment,),
        ).fetchone()["m"]
        if last is not None and t - last < ROTATION_COOLDOWN_SECONDS:
            self._event("edge_rotation_deferred", {
                "edge": row.get("name"), "edge_id": row["id"],
                "segment": segment, "reason": "cooldown",
                "standby": standby["name"],
            })
            return
        self.db.execute(
            "UPDATE edges SET role = 'active' WHERE id = ?",
            (standby["id"],),
        )
        self.db.execute(
            "UPDATE edges SET role = 'burned', last_rotated_at = ?"
            " WHERE id = ?",
            (t, row["id"]),
        )
        self._event("edge_rotated", {
            "segment": segment,
            "from_edge": row.get("name"), "from_edge_id": row["id"],
            "to_edge": standby["name"], "to_edge_id": standby["id"],
        })

    def _edge_view(self, row, t):
        """One edge as the panel and the admin API show it: the row,
        plus the computed liveness. Caller holds the lock."""
        view = dict(row)
        beat = view.get("last_heartbeat")
        view["heartbeat_age_seconds"] = (
            None if beat is None else round(t - beat, 1))
        view["alive"] = bool(
            beat is not None and t - beat <= EDGE_STALE_SECONDS)
        eye_ts = view.get("eye_ts")
        view["eye_age_seconds"] = (
            None if eye_ts is None else round(t - eye_ts, 1))
        view["eye_silent"] = bool(
            eye_ts is not None and t - eye_ts > EYE_SILENCE_SECONDS)
        view["verdict"] = self._verdict_of(view, t)
        return view

    def admin_edges(self):
        """The stage-8 fleet view: every edge with liveness, eye
        state and verdict, plus the nodes' last heartbeats (from
        the existing node heartbeat events — the same scan the
        dashboard does). Reading evaluates the state machine first,
        so a verdict that ripened since the last report — a pulse
        that went stale, a silence that crossed its line — is
        settled and audited here, not left waiting for traffic."""
        with self.lock:
            t = now()
            rows = [
                self._evaluate_edge(dict(r), t)
                for r in self.db.execute(
                    "SELECT * FROM edges ORDER BY id"
                ).fetchall()
            ]
            self.db.commit()
            last_beat = {}
            for r in self.db.execute(
                "SELECT ts, payload FROM events"
                " WHERE kind = 'node_heartbeat' ORDER BY ts DESC"
                " LIMIT 500"
            ).fetchall():
                name = json.loads(r["payload"]).get("node")
                if name is not None and name not in last_beat:
                    last_beat[name] = r["ts"]
            nodes = [
                {"name": name, "last_heartbeat": ts}
                for name, ts in sorted(last_beat.items())
            ]
            assignments = {}
            for segment in SEGMENTS:
                assigned = self._assigned_edge(segment)
                assignments[segment] = (
                    assigned["name"] if assigned else None)
            recent_kinds = (
                "edge_verdict", "edge_rotated",
                "edge_rotation_urgent", "edge_rotation_deferred",
                "eye_silent",
            )
            marks = ",".join("?" for _ in recent_kinds)
            recent = [
                {"ts": r["ts"], "kind": r["kind"],
                 "payload": json.loads(r["payload"])}
                for r in self.db.execute(
                    f"SELECT ts, kind, payload FROM events"
                    f" WHERE kind IN ({marks})"
                    " ORDER BY ts DESC LIMIT 20",
                    recent_kinds,
                ).fetchall()
            ]
            witnesses = {}
            for w in self.db.execute(
                "SELECT edge_id, eye_id, reachable, latency_ms, ts"
                " FROM eye_witness ORDER BY eye_id"
            ).fetchall():
                witnesses.setdefault(w["edge_id"], []).append({
                    "eye_id": w["eye_id"],
                    "reachable": bool(w["reachable"]),
                    "latency_ms": w["latency_ms"],
                    "ts": w["ts"],
                    "age_seconds": round(t - w["ts"], 1),
                })
            views = []
            for r in rows:
                view = self._edge_view(r, t)
                # Each eye's own witness, beside the aggregate the
                # verdict machine reads: freshness and reachability
                # per phone, so one eye's health can no longer
                # mask another's silence in what the operator sees.
                view["eyes"] = witnesses.get(r["id"], [])
                views.append(view)
            return 200, {
                "edges": views,
                "nodes": nodes,
                "assignments": assignments,
                "events": recent,
                "stale_after_seconds": EDGE_STALE_SECONDS,
            }

    def set_node_engine(self, node_id, engine):
        """The engine toggle (stage 6). One field on the node row —
        the core stores no engine-specific state anywhere else, which
        is the whole point of the engine-independent design."""
        with self.lock:
            if engine not in ENGINES:
                return 400, {
                    "error": f"engine must be one of {list(ENGINES)}"
                }
            row = self.db.execute(
                "SELECT * FROM nodes WHERE id = ?", (node_id,)
            ).fetchone()
            if row is None:
                return 404, {"error": "no such node"}
            self.db.execute(
                "UPDATE nodes SET engine = ? WHERE id = ?",
                (engine, node_id),
            )
            self._event(
                "node_engine_changed",
                {"node_id": node_id, "engine": engine},
            )
            self.db.commit()
            row = self.db.execute(
                "SELECT * FROM nodes WHERE id = ?", (node_id,)
            ).fetchone()
            return 200, {"node": dict(row)}

    def node_heartbeat(self, node_name, engine=None,
                       engine_version=None):
        with self.lock:
            payload = {"node": node_name}
            if engine:
                payload["engine"] = engine
            if engine_version:
                payload["engine_version"] = engine_version
            self._event("node_heartbeat", payload)
            self.db.commit()
            return 200, {"ok": True, "node": node_name}

    def list_events(self):
        with self.lock:
            rows = self.db.execute(
                "SELECT id, ts, kind, payload FROM events ORDER BY id"
            ).fetchall()
            return 200, {
                "events": [
                    {
                        "id": r["id"],
                        "ts": r["ts"],
                        "kind": r["kind"],
                        "payload": json.loads(r["payload"]),
                    }
                    for r in rows
                ]
            }

    # -- admin / panel (stage 7) --------------------------------------
    # Everything the admin panel shows comes through these methods.
    # The panel is a reader and a requester, never a second writer:
    # it holds no database access of its own (the one-door rule,
    # stage 4 decision). Anything the dashboard displays must be
    # computable from the core's own tables — if a number cannot be
    # derived here, the panel does not show it.

    #: The sustainability trigger from the stage-7 decision (notebook
    #: 4.11): when the recurring monthly server spend crosses this
    #: line, the funding model gets decided. The panel's job is only
    #: to make the crossing impossible to miss.
    COST_ALARM_EUR = 50.0

    def _cost_summary(self):
        """Recurring monthly burn from the costs ledger. Caller holds
        the lock. Yearly rows are spread over twelve months; one-off
        rows are real spend but not burn rate, so they are reported
        separately and stay out of the alarm figure."""
        rows = self.db.execute("SELECT * FROM costs").fetchall()
        monthly = 0.0
        one_off_total = 0.0
        for r in rows:
            amount = r["amount_eur"] or 0.0
            if r["period"] == "monthly":
                monthly += amount
            elif r["period"] == "yearly":
                monthly += amount / 12.0
            elif r["period"] == "one-off":
                one_off_total += amount
        return {
            "monthly_recurring_eur": round(monthly, 2),
            "one_off_total_eur": round(one_off_total, 2),
            "alarm_eur": self.COST_ALARM_EUR,
            "alarm": monthly >= self.COST_ALARM_EUR,
        }

    def list_costs(self):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM costs ORDER BY id"
            ).fetchall()
            return 200, {
                "costs": [dict(r) for r in rows],
                "summary": self._cost_summary(),
            }

    def add_cost(self, label, amount_eur, period="monthly",
                 renewal_date=None, node_id=None):
        with self.lock:
            if not isinstance(label, str) or not label.strip():
                return 400, {"error": "label required"}
            if not isinstance(amount_eur, (int, float)) \
                    or isinstance(amount_eur, bool) or amount_eur < 0:
                return 400, {"error": "amount_eur must be a number >= 0"}
            if period not in ("monthly", "yearly", "one-off"):
                return 400, {
                    "error": "period must be monthly, yearly or one-off"
                }
            if node_id is not None:
                node = self.db.execute(
                    "SELECT id FROM nodes WHERE id = ?", (node_id,)
                ).fetchone()
                if node is None:
                    return 404, {"error": "no such node"}
            cur = self.db.execute(
                "INSERT INTO costs (node_id, label, amount_eur, period,"
                " renewal_date) VALUES (?, ?, ?, ?, ?)",
                (node_id, label.strip(), float(amount_eur), period,
                 renewal_date),
            )
            self._event("cost_added", {"cost_id": cur.lastrowid,
                                       "label": label.strip(),
                                       "amount_eur": float(amount_eur),
                                       "period": period})
            self.db.commit()
            row = self.db.execute(
                "SELECT * FROM costs WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            return 201, {"cost": dict(row),
                         "summary": self._cost_summary()}

    def _apply_revoke(self, user_id):
        """The revoke itself, shared by the panel's kill switch and
        the concurrency ceiling's escalation. Caller holds the lock
        and writes the audit event, so each path names its own
        reason. The row and the tree stay — attribution history is
        never deleted (design rule since the audit)."""
        t = now()
        self.db.execute(
            "UPDATE users SET status = 'revoked' WHERE id = ?",
            (user_id,),
        )
        self.db.execute(
            "UPDATE subscriptions SET status = 'revoked',"
            " revoked_at = ? WHERE user_id = ? AND status = 'live'",
            (t, user_id),
        )
        self.db.execute(
            "UPDATE invites SET status = 'revoked',"
            " revoked_at = ? WHERE owner_id = ? AND status = 'live'",
            (t, user_id),
        )

    def revoke_user(self, user_id):
        """The panel's kill switch for one user: the account is
        marked revoked and both permanent links die in the same
        transaction."""
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if row is None:
                return 404, {"error": "no such user"}
            self._apply_revoke(user_id)
            self._event("user_revoked", {"user_id": user_id})
            self.db.commit()
            return 200, {"user": self._user_dict(user_id)}

    def flag_user(self, user_id, reason):
        """Set the suspicion flag on one user (stage 9, pulled
        forward). A watch marker only: status, links, credentials
        and rendering are untouched — the account works exactly as
        before. The reason is required: a flag without a stated
        reason is an accusation nobody can later audit, so it is
        refused. Re-flagging an already flagged user updates the
        reason and the timestamp, and writes a fresh event."""
        if not isinstance(reason, str) or not reason.strip():
            return 400, {"error": "reason required"}
        reason = reason.strip()
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if row is None:
                return 404, {"error": "no such user"}
            self.db.execute(
                "UPDATE users SET flagged = 1, flag_reason = ?,"
                " flagged_at = ? WHERE id = ?",
                (reason, now(), user_id),
            )
            self._event("user_flagged",
                        {"user_id": user_id, "reason": reason})
            self.db.commit()
            return 200, {"user": self._user_dict(user_id)}

    def unflag_user(self, user_id):
        """Clear the suspicion flag: the watch ends, the audit
        trail (the user_flagged event and its reason) stays in the
        event log where it belongs."""
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if row is None:
                return 404, {"error": "no such user"}
            self.db.execute(
                "UPDATE users SET flagged = 0, flag_reason = NULL,"
                " flagged_at = NULL WHERE id = ?",
                (user_id,),
            )
            self._event("user_unflagged", {"user_id": user_id})
            self.db.commit()
            return 200, {"user": self._user_dict(user_id)}

    def rotate_credentials(self, user_id, reason):
        """Fresh engine credentials for one user, replacing the old
        ones in the same row. This is the one operation that kills
        copies of a user's config wherever they were pasted: the
        node agents render only the current credentials, so the old
        UUID/passwords stop working at the next render, while the
        subscription link itself stays live and the owner's apps
        pick the new config up on their next refresh. (A link reset,
        by contrast, changes only the token — see
        _mint_credentials.) Caller holds the lock."""
        self.db.execute(
            "INSERT OR REPLACE INTO credentials (user_id, vless_uuid,"
            " hysteria2_password, tuic_uuid, tuic_password,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                user_id,
                str(uuid.uuid4()),
                secrets.token_urlsafe(18),
                str(uuid.uuid4()),
                secrets.token_urlsafe(18),
                now(),
            ),
        )
        self._event("credentials_rotated",
                    {"user_id": user_id, "reason": reason})

    def upsert_edge(self, name, host, vless_port=None,
                    hysteria2_port=None, tuic_port=None,
                    segment=None, role=None):
        """Register (or update) an edge as a renderable endpoint
        (stage 8): name, host, the three public ports, the segment
        it serves and its role there. Naming an edge 'active' for a
        segment demotes that segment's previous active edge to
        standby — a segment has exactly one active edge, always."""
        for label, port in (("vless_port", vless_port),
                            ("hysteria2_port", hysteria2_port),
                            ("tuic_port", tuic_port)):
            if port is not None and (
                    not isinstance(port, int)
                    or isinstance(port, bool)
                    or not 1 <= port <= 65535):
                return 400, {"error": f"{label} must be a port number"}
        if segment is not None and segment not in SEGMENTS:
            return 400, {"error": "unknown segment"}
        if role is not None and role not in (
                "active", "standby", "burned"):
            return 400, {"error": "unknown role"}
        if role == "active" and not segment:
            return 400, {
                "error": "an active edge needs a segment"}
        with self.lock:
            row = self._edge_row_by_name(name)
            created = row is None
            if created:
                cur = self.db.execute(
                    "INSERT INTO edges (name, status) VALUES"
                    " (?, 'active')",
                    (name,),
                )
                edge_id = cur.lastrowid
            else:
                edge_id = row["id"]
            self.db.execute(
                "UPDATE edges SET host = ?, vless_port = ?,"
                " hysteria2_port = ?, tuic_port = ?, segment = ?,"
                " role = ? WHERE id = ?",
                (host, vless_port, hysteria2_port, tuic_port,
                 segment, role, edge_id),
            )
            if role == "active":
                self.db.execute(
                    "UPDATE edges SET role = 'standby'"
                    " WHERE segment = ? AND role = 'active'"
                    " AND status = 'active' AND id != ?",
                    (segment, edge_id),
                )
            self._event("edge_updated", {
                "edge_id": edge_id, "name": name,
                "segment": segment, "role": role,
                "created": created,
            })
            self.db.commit()
            row = self.db.execute(
                "SELECT * FROM edges WHERE id = ?", (edge_id,)
            ).fetchone()
            return (201 if created else 200), {"edge": dict(row)}

    def set_edge_role(self, edge_id, role):
        """Move one edge between roles by hand (stage 8): the
        operator's manual override of the assignment — promote a
        standby, park an active edge, mark one burned. Making an
        edge active demotes the segment's previous active edge to
        standby, exactly as registration does."""
        if role not in ("active", "standby", "burned"):
            return 400, {"error": "unknown role"}
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM edges WHERE id = ?", (edge_id,)
            ).fetchone()
            if row is None:
                return 404, {"error": "no such edge"}
            if role == "active" and not row["segment"]:
                return 400, {
                    "error": "an active edge needs a segment"}
            if role == "active":
                self.db.execute(
                    "UPDATE edges SET role = 'standby'"
                    " WHERE segment = ? AND role = 'active'"
                    " AND status = 'active' AND id != ?",
                    (row["segment"], edge_id),
                )
            self.db.execute(
                "UPDATE edges SET role = ? WHERE id = ?",
                (role, edge_id),
            )
            self._event("edge_role_changed", {
                "edge_id": edge_id, "name": row["name"],
                "segment": row["segment"], "role": role,
            })
            self.db.commit()
            row = self.db.execute(
                "SELECT * FROM edges WHERE id = ?", (edge_id,)
            ).fetchone()
            return 200, {"edge": dict(row)}

    def set_node_draining(self, node_id, draining):
        """Set or clear a node's draining flag (stage 8). Draining
        is deliberately shallow: the node keeps serving the config
        it already rendered — nobody connected through it is cut —
        but the core passes it over when choosing the engine for
        NEW renders, and the node is told the flag on its next
        config fetch. No session migration is promised or faked."""
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM nodes WHERE id = ?", (node_id,)
            ).fetchone()
            if row is None:
                return 404, {"error": "no such node"}
            self.db.execute(
                "UPDATE nodes SET draining = ? WHERE id = ?",
                (1 if draining else 0, node_id),
            )
            self._event("node_draining_set", {
                "node_id": node_id, "name": row["name"],
                "draining": bool(draining),
            })
            self.db.commit()
            row = self.db.execute(
                "SELECT * FROM nodes WHERE id = ?", (node_id,)
            ).fetchone()
            return 200, {"node": dict(row)}

    def revoke_edge(self, edge_id):
        """Marks an edge revoked in the inventory and writes the
        audit event. This is the panel half of the captured-edge
        story: the state flip and the record. Physically failing
        traffic over to a fresh edge is the rotation machinery
        (stage 8); this method does not pretend to do it."""
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM edges WHERE id = ?", (edge_id,)
            ).fetchone()
            if row is None:
                return 404, {"error": "no such edge"}
            self.db.execute(
                "UPDATE edges SET status = 'revoked' WHERE id = ?",
                (edge_id,),
            )
            self._event("edge_revoked", {"edge_id": edge_id})
            self.db.commit()
            row = self.db.execute(
                "SELECT * FROM edges WHERE id = ?", (edge_id,)
            ).fetchone()
            return 200, {"edge": dict(row)}

    def _user_signals(self, rows):
        """The per-user signal summary the panel's flagged view
        reads (stage 9): how many children hang under the user, how
        often their links/credentials were reset, how many
        concurrency strikes they carry, and when a connection last
        arrived on one of their doors. All of it is read from data
        the core already keeps — the event log and the door
        attribution window. Caller holds the lock."""
        children = {}
        for r in self.db.execute(
            "SELECT parent_id, COUNT(*) AS c FROM users"
            " WHERE parent_id IS NOT NULL GROUP BY parent_id"
        ).fetchall():
            children[r["parent_id"]] = r["c"]
        resets = {}
        strikes = {}
        for r in self.db.execute(
            "SELECT kind, payload FROM events WHERE kind IN"
            " ('subscription_reset', 'invite_reset',"
            " 'credentials_rotated', 'concurrent_breach')"
        ).fetchall():
            uid = json.loads(r["payload"]).get("user_id")
            if uid is None:
                continue
            if r["kind"] == "concurrent_breach":
                strikes[uid] = strikes.get(uid, 0) + 1
            else:
                resets[uid] = resets.get(uid, 0) + 1
        signals = {}
        for row in rows:
            last = None
            for door in (row["door_tcp"], row["door_hy2"],
                         row["door_tuic"]):
                for _ip, ts in self._door_conns.get(door, []):
                    if last is None or ts > last:
                        last = ts
            signals[row["id"]] = {
                "children": children.get(row["id"], 0),
                "resets": resets.get(row["id"], 0),
                "strikes": strikes.get(row["id"], 0),
                "last_activity": last,
            }
        return signals

    def _user_usage(self, row, sig, t):
        """The no-usage marker for one user, derived only from
        records the core already keeps — no new tracking anywhere.

        "Use" here means a connection on one of the user's doors.
        The core logs no subscription-fetch event, so a fetched-
        but-never-connected account counts as unused; and door
        reports live only in the attribution window (in memory, by
        design — nothing there is history), so a concurrency strike
        in the durable event log also counts as proof of use: a
        breach cannot happen without connections. Idle is the
        narrow remainder: not the public root, older than
        IDLE_AFTER_SECONDS, and silent in every record above."""
        last = sig["last_activity"]
        idle = (
            not row["is_public_root"]
            and last is None
            and sig["strikes"] == 0
            and t - row["created_at"] > IDLE_AFTER_SECONDS
        )
        return {"last_activity": last, "idle": idle}

    def _usage_bytes(self, t):
        """Per-user byte totals from the usage ledger: today's
        (Athens day) up/down and the all-days totals, keyed by user
        id. Users with no ledger rows are absent; the caller reads
        them as zero. Caller holds the lock."""
        today = athens_day(t)
        out = {}
        for r in self.db.execute(
            "SELECT user_id,"
            " SUM(CASE WHEN day = ? THEN up_bytes ELSE 0 END)"
            "   AS today_up,"
            " SUM(CASE WHEN day = ? THEN down_bytes ELSE 0 END)"
            "   AS today_down,"
            " SUM(up_bytes) AS total_up,"
            " SUM(down_bytes) AS total_down"
            " FROM usage_daily GROUP BY user_id",
            (today, today),
        ).fetchall():
            out[r["user_id"]] = {
                "today_up": r["today_up"] or 0,
                "today_down": r["today_down"] or 0,
                "total_up": r["total_up"] or 0,
                "total_down": r["total_down"] or 0,
            }
        return out

    def list_users(self):
        """The panel's user table: every account with its place in
        the tree, its suspicion flag, its signal summary, its
        no-usage marker and its byte totals from the usage ledger.
        No link tokens and no credentials — the panel revokes and
        resets through the dedicated endpoints; it never needs to
        see a live link."""
        with self.lock:
            rows = self.db.execute(
                "SELECT id, parent_id, display_name, telegram_id,"
                " user_code, segment, is_public_root, status,"
                " flagged, flag_reason, flagged_at, door_tcp,"
                " door_hy2, door_tuic, created_at FROM users"
                " ORDER BY id"
            ).fetchall()
            signals = self._user_signals(rows)
            t = now()
            byte_totals = self._usage_bytes(t)
            zero = {"today_up": 0, "today_down": 0,
                    "total_up": 0, "total_down": 0}
            users = []
            for r in rows:
                u = dict(r)
                for door_col in ("door_tcp", "door_hy2", "door_tuic"):
                    u.pop(door_col, None)
                u["signals"] = signals[r["id"]]
                u["usage"] = self._user_usage(r, signals[r["id"]], t)
                u["usage_bytes"] = byte_totals.get(r["id"], zero)
                users.append(u)
            return 200, {"users": users}

    def check_updates(self):
        """One watchman pass: ask GitHub for the newest release of
        each engine and remember the answer. A failed fetch is
        recorded as an error on that engine, never raised — the
        panel must be able to show 'the check itself failed'."""
        results = {}
        for engine, repo in ENGINE_REPOS.items():
            try:
                rel = self._release_fetcher(repo)
                results[engine] = {
                    "latest": rel.get("tag", ""),
                    "url": rel.get("url", ""),
                    "checked_at": now(),
                    "error": None,
                }
            except Exception as e:  # network, JSON, rate limit...
                results[engine] = {
                    "latest": None,
                    "url": "",
                    "checked_at": now(),
                    "error": str(e)[:200],
                }
        with self.lock:
            self._updates = results
            self._event("update_check", {
                e: (r["latest"] if r["error"] is None else "error")
                for e, r in results.items()
            })
            self.db.commit()
        return 200, self._updates_view()

    def _updates_view(self):
        """Watchman state joined with what the fleet actually runs:
        each node's latest heartbeat carries its engine and version.
        Caller does not need the lock for the heartbeat scan (it
        takes it itself); keep calls outside other locked sections.
        """
        with self.lock:
            running = {}
            for r in self.db.execute(
                "SELECT payload FROM events"
                " WHERE kind = 'node_heartbeat' ORDER BY ts DESC"
                " LIMIT 500"
            ).fetchall():
                p = json.loads(r["payload"])
                name = p.get("node")
                if name is not None and name not in running:
                    running[name] = {
                        "engine": p.get("engine"),
                        "version": p.get("engine_version"),
                    }
            updates = dict(self._updates)
        engines = {}
        for engine in ENGINE_REPOS:
            info = updates.get(engine) or {
                "latest": None, "url": "", "checked_at": None,
                "error": None,
            }
            nodes = [
                {"node": name, "version": r["version"]}
                for name, r in sorted(running.items())
                if r["engine"] == engine
            ]
            available = bool(
                info["latest"]
                and any(n["version"] and n["version"] != info["latest"]
                        for n in nodes)
            )
            engines[engine] = {**info, "running": nodes,
                               "update_available": available}
        return {"engines": engines}

    def updates_status(self):
        return 200, self._updates_view()

    # -- concurrency counting (the stage-5 ceiling, completed) ------
    # The anti-sharing ceiling from the issuance decision (notebook
    # 4.6): one config is for one person with their own devices.
    # What is countable in this architecture is the number of
    # DISTINCT REAL SOURCE IPs a user's config connects from inside
    # a sliding window — also exactly the signal that means
    # "shared": one person is one household plus a phone network; a
    # config pasted to friends lights up from several households at
    # once.
    #
    # Attribution comes from the doors, not from the engines:
    # sing-box exposes no per-user live connection count through any
    # stock API (verified against 1.14.12 — its successful
    # connections are not even logged), and behind a blank edge the
    # node never sees a real source IP. So every user connects
    # through their own edge ports. The edge forwards a whole door
    # range to the node and reports, per accepted connection, only
    # (door, source IP, time) — it holds no user data and learns
    # nothing; the core alone knows which user a door belongs to.
    #
    # What COUNTS toward the ceiling, though, is not the connection
    # event but the traffic (29 Dec 2026): the edge's byte deltas
    # are attributed per (door, source IP), and an IP enters the
    # count only when its bytes on the user's doors clear the
    # real-traffic floor (COUNT_MIN_BYTES in total, with at least
    # one byte back down from the node). Connection events still
    # feed liveness (the panel's last-activity signal), but a bare
    # connect — a port scan, a banner grab, internet background
    # noise — moves no counted bytes and can never become a
    # strike. Before this split, exactly that noise fired a
    # breach on the linkless public root — five scanner IPs on
    # the first doors, credentials rotated for a "sharing" that
    # never happened, because the anchor has no live links and
    # no real client could have been on its doors at all.

    def ingest_edge_stats(self, edge_name, connections, usage=None):
        """One edge report: connections [{door, ip, ts}] and,
        optionally, byte deltas [{door, ip, up, down, ts}] (the ip
        is present on edges new enough to attribute bytes per
        source; older edges omit it and their bytes accumulate
        unattributed, qualifying nobody). The connections are
        stored in memory only — a core restart forgets the window
        and the next reports (a minute apart) rebuild it; nothing
        there is history. The byte deltas are the opposite: they
        land in the durable per-source accumulation in this same
        commit, and the usage ledger is credited from it under
        the real-traffic floor (see _accumulate_usage). A report
        without the usage half (an older edge) is accepted and
        changes no usage."""
        with self.lock:
            t = now()
            for c in connections or []:
                try:
                    door = int(c["door"])
                    ip = str(c["ip"])
                    ts = float(c.get("ts") or t)
                except (KeyError, TypeError, ValueError):
                    continue
                self._door_conns.setdefault(door, []).append((ip, ts))
            self._ingest_usage(usage, t)
            self._prune_stats(t)
            self._evaluate_ceiling(t)
            self.db.commit()
            return 200, {"ok": True, "doors": len(self._door_conns)}

    def _ingest_usage(self, usage, t):
        """Per-door byte deltas from one edge report, attributed
        to the door's owner and accumulated per (door, source IP)
        under the Athens day of each delta's own timestamp; the
        usage ledger is credited from that accumulation under the
        real-traffic floor (see _accumulate_usage). Caller holds
        the lock and commits. Unknown doors belong to nobody and
        are dropped, exactly like unknown-door connections; a
        malformed row is skipped, never fatal — the edge's report
        must not be able to take the ledger down with it."""
        if not usage:
            return
        owners = {}
        for r in self.db.execute(
            "SELECT id, door_tcp, door_hy2, door_tuic FROM users"
            " WHERE door_tcp IS NOT NULL"
        ).fetchall():
            for col in ("door_tcp", "door_hy2", "door_tuic"):
                if r[col] is not None:
                    owners[r[col]] = r["id"]
        for entry in usage:
            try:
                door = int(entry["door"])
                up = max(0, int(entry.get("up") or 0))
                down = max(0, int(entry.get("down") or 0))
                ts = float(entry.get("ts") or t)
            except (KeyError, TypeError, ValueError):
                continue
            user_id = owners.get(door)
            if user_id is None or (up == 0 and down == 0):
                continue
            ip = entry.get("ip")
            if ip:
                # The ceiling's half of the delta: attributed to
                # the source that actually moved the bytes, kept
                # in the in-memory window beside the connection
                # events. Rows without an ip (an older edge)
                # accumulate unattributed in _accumulate_usage
                # and qualify nobody.
                self._door_bytes.setdefault(
                    (door, str(ip)), []).append((ts, up, down))
            self._accumulate_usage(
                user_id, door, str(ip) if ip else "",
                athens_day(ts), up, down)

    def _accumulate_usage(self, user_id, door, ip, day, up, down):
        """One byte delta into the raw per-source accumulation —
        and from there into the usage ledger, but only for a
        source that actually engaged the node. The raw row
        (usage_door_ip_daily) totals every delta per (door,
        source IP, Athens day), noise included; the ledger
        (usage_daily) is credited only once that day total clears
        the same real-traffic floor the ceiling reads
        (COUNT_MIN_BYTES in total, at least one byte back down),
        and then with the source's FULL day total — a real
        session's first small delta counts too, it just waits
        until the session has proven itself. Qualification reads
        the day total, never a single 60-second report delta.
        The credited_* columns remember what the ledger already
        holds for the source, so each report credits only the
        difference and no byte is ever counted twice. Rows with
        no source IP (an older edge) accumulate under the empty
        string and can never qualify: knocking is not usage, and
        neither is the unattributable. Caller holds the lock and
        commits."""
        self.db.execute(
            "INSERT INTO usage_door_ip_daily"
            " (user_id, door, ip, day, up_bytes, down_bytes)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(door, ip, day) DO UPDATE SET"
            " up_bytes = up_bytes + excluded.up_bytes,"
            " down_bytes = down_bytes + excluded.down_bytes",
            (user_id, door, ip, day, up, down),
        )
        row = self.db.execute(
            "SELECT up_bytes, down_bytes, credited_up, credited_down"
            " FROM usage_door_ip_daily"
            " WHERE door = ? AND ip = ? AND day = ?",
            (door, ip, day),
        ).fetchone()
        qualified_up = qualified_down = 0
        if ip and row["down_bytes"] > 0 and (
                row["up_bytes"] + row["down_bytes"]
                >= COUNT_MIN_BYTES):
            qualified_up = row["up_bytes"]
            qualified_down = row["down_bytes"]
        credit_up = qualified_up - row["credited_up"]
        credit_down = qualified_down - row["credited_down"]
        if credit_up <= 0 and credit_down <= 0:
            return
        self.db.execute(
            "INSERT INTO usage_daily"
            " (user_id, day, up_bytes, down_bytes)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT(user_id, day) DO UPDATE SET"
            " up_bytes = up_bytes + excluded.up_bytes,"
            " down_bytes = down_bytes + excluded.down_bytes",
            (user_id, day, max(0, credit_up), max(0, credit_down)),
        )
        self.db.execute(
            "UPDATE usage_door_ip_daily"
            " SET credited_up = ?, credited_down = ?"
            " WHERE door = ? AND ip = ? AND day = ?",
            (qualified_up, qualified_down, door, ip, day),
        )

    def _prune_stats(self, t):
        cutoff = t - STATS_WINDOW_SECONDS
        self._door_conns = {
            door: [e for e in events if e[1] >= cutoff]
            for door, events in self._door_conns.items()
        }
        self._door_conns = {
            d: ev for d, ev in self._door_conns.items() if ev
        }
        self._door_bytes = {
            key: [e for e in entries if e[0] >= cutoff]
            for key, entries in self._door_bytes.items()
        }
        self._door_bytes = {
            k: ev for k, ev in self._door_bytes.items() if ev
        }

    def _counted_ips(self):
        """{user_code: {ip, ...}} over the window — the IPs that
        count toward the ceiling. An IP qualifies only when the
        bytes attributed to it on the user's doors clear the
        real-traffic floor: at least COUNT_MIN_BYTES in total and
        at least one byte back down from the node (see the
        COUNT_MIN_BYTES note). Connection events alone never
        qualify anyone — they are liveness, not use. Caller holds
        the lock; the byte window is pruned on every ingest."""
        totals = {}
        for (door, ip), entries in self._door_bytes.items():
            acc = totals.setdefault((door, ip), [0, 0])
            for _ts, up, down in entries:
                acc[0] += up
                acc[1] += down
        qualified = {}
        for (door, ip), (up, down) in totals.items():
            if down > 0 and up + down >= COUNT_MIN_BYTES:
                qualified.setdefault(door, set()).add(ip)
        by_user = {}
        for r in self.db.execute(
            "SELECT user_code, door_tcp, door_hy2, door_tuic"
            " FROM users WHERE door_tcp IS NOT NULL"
            " AND user_code IS NOT NULL"
        ).fetchall():
            ips = set()
            for door in (r["door_tcp"], r["door_hy2"], r["door_tuic"]):
                ips |= qualified.get(door, set())
            if ips:
                by_user[r["user_code"]] = ips
        return by_user

    def _evaluate_ceiling(self, t):
        """Breach handling, run after every ingest. Caller holds the
        lock and commits. A user over the ceiling starts a grace
        clock; still over when it runs out, their credentials rotate
        (shared copies die; the owner's subscription refresh heals
        their own apps) and a strike is recorded. The third strike
        inside a week revokes the account outright — rotation was
        offered and the sharing went on."""
        by_user = self._counted_ips()
        codes = {
            r["user_code"]: r["id"]
            for r in self.db.execute(
                "SELECT id, user_code FROM users"
                " WHERE status = 'active' AND user_code IS NOT NULL"
            ).fetchall()
        }
        for code, user_id in codes.items():
            ips = by_user.get(code, set())
            if len(ips) <= MAX_DISTINCT_IPS:
                self._over_since.pop(user_id, None)
                continue
            since = self._over_since.setdefault(user_id, t)
            if t - since < BREACH_GRACE_SECONDS:
                continue
            # Strikes are separated by the window: the reports that
            # caused the last strike keep arriving for a while, and
            # they must not fire the next one. A new strike needs a
            # crossing that is still there after the old data has
            # aged out — continuous sharing therefore escalates
            # strike by strike (rotation, rotation, revocation)
            # instead of machine-gunning to revocation in a minute.
            fired = self._fired_at.get(user_id)
            if fired is not None and t - fired < STATS_WINDOW_SECONDS:
                continue
            self._over_since.pop(user_id, None)
            self._fired_at[user_id] = t
            self.rotate_credentials(user_id, "concurrent_ceiling")
            self._event("concurrent_breach", {
                "user_id": user_id,
                "user_code": code,
                "distinct_ips": len(ips),
                "ips": sorted(ips),
                "ceiling": MAX_DISTINCT_IPS,
            })
            strikes = sum(
                1
                for r in self.db.execute(
                    "SELECT payload FROM events"
                    " WHERE kind = 'concurrent_breach' AND ts >= ?",
                    (t - 7 * 86400.0,),
                ).fetchall()
                if json.loads(r["payload"]).get("user_id") == user_id
            )
            if strikes >= BREACH_STRIKES_TO_REVOKE:
                self._apply_revoke(user_id)
                self._event("user_revoked", {
                    "user_id": user_id,
                    "via": "concurrent_ceiling",
                    "strikes": strikes,
                })

    def live_view(self):
        """What the panel shows about right now: per-user distinct
        source IPs inside the window, and who is over the ceiling.
        These are the counted IPs (the real-traffic floor applied)
        — the same set the ceiling itself reads, so the panel can
        never show a "sharing" the system would not act on."""
        with self.lock:
            by_user = self._counted_ips()
            return 200, {
                "window_seconds": STATS_WINDOW_SECONDS,
                "ceiling": MAX_DISTINCT_IPS,
                "users": {
                    code: {
                        "distinct_ips": len(ips),
                        "ips": sorted(ips),
                        "over_ceiling": len(ips) > MAX_DISTINCT_IPS,
                    }
                    for code, ips in sorted(by_user.items())
                },
            }

    def admin_stats(self):
        """One read for the whole dashboard: users and tree growth,
        nodes with their last heartbeat, edges, the last day's event
        volume and error count, the fleet's bytes served today from
        the usage ledger, and the cost summary. Error events
        are kinds whose name carries 'error' or 'fail' — the core
        logs few today, and the definition is deliberately simple so
        the number can never quietly flatter us."""
        with self.lock:
            t = now()
            day = 86400.0
            users_total = self.db.execute(
                "SELECT COUNT(*) AS c FROM users"
            ).fetchone()["c"]
            users_active = self.db.execute(
                "SELECT COUNT(*) AS c FROM users"
                " WHERE status = 'active'"
            ).fetchone()["c"]
            by_segment = {
                r["segment"]: r["c"]
                for r in self.db.execute(
                    "SELECT segment, COUNT(*) AS c FROM users"
                    " GROUP BY segment"
                ).fetchall()
            }
            growth = [
                {"date": r["d"], "signups": r["c"]}
                for r in self.db.execute(
                    "SELECT date(created_at, 'unixepoch') AS d,"
                    " COUNT(*) AS c FROM users"
                    " WHERE created_at >= ? GROUP BY d ORDER BY d",
                    (t - 14 * day,),
                ).fetchall()
            ]
            # Inlined rather than via list_nodes()/list_edges():
            # the core lock is a plain Lock, not re-entrant.
            node_rows = self.db.execute(
                "SELECT * FROM nodes ORDER BY id"
            ).fetchall()
            last_beat = {}
            for r in self.db.execute(
                "SELECT ts, payload FROM events"
                " WHERE kind = 'node_heartbeat' ORDER BY ts DESC"
                " LIMIT 500"
            ).fetchall():
                name = json.loads(r["payload"]).get("node")
                if name is not None and name not in last_beat:
                    last_beat[name] = r["ts"]
            nodes = [
                {**dict(n), "last_heartbeat": last_beat.get(n["name"])}
                for n in node_rows
            ]
            edge_rows = self.db.execute(
                "SELECT * FROM edges ORDER BY id"
            ).fetchall()
            events_24h = self.db.execute(
                "SELECT COUNT(*) AS c FROM events WHERE ts >= ?",
                (t - day,),
            ).fetchone()["c"]
            error_events_24h = self.db.execute(
                "SELECT COUNT(*) AS c FROM events WHERE ts >= ?"
                " AND (kind LIKE '%error%' OR kind LIKE '%fail%')",
                (t - day,),
            ).fetchone()["c"]
            fleet_today = self.db.execute(
                "SELECT COALESCE(SUM(up_bytes), 0) AS up,"
                " COALESCE(SUM(down_bytes), 0) AS down"
                " FROM usage_daily WHERE day = ?",
                (athens_day(t),),
            ).fetchone()
            return 200, {
                "users": {
                    "total": users_total,
                    "active": users_active,
                    "by_segment": by_segment,
                    "growth_14d": growth,
                },
                "usage": {
                    "today_up": fleet_today["up"],
                    "today_down": fleet_today["down"],
                },
                "nodes": nodes,
                "edges": [dict(r) for r in edge_rows],
                "events": {
                    "last_24h": events_24h,
                    "errors_last_24h": error_events_24h,
                },
                "costs": self._cost_summary(),
            }


def make_handler(core, api_tokens, eye_token=None):
    if isinstance(api_tokens, str):
        api_tokens = {api_tokens}
    bearer_values = {f"Bearer {t}" for t in api_tokens if t}
    # The eye's credential stands apart from the API tokens: it
    # authorises the eye's two routes (POST /eye/report and
    # GET /eye/edges) and nothing else, and no API token authorises
    # those routes. The eye is a phone in someone else's
    # pocket; its compromise must buy an attacker exactly one thing —
    # lying about reachability — and even that only feeds a verdict
    # that also needs the edge's own pulse to agree.
    eye_bearer = f"Bearer {eye_token}" if eye_token else None

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # keep test output clean
            pass

        def _send(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_text(
            self,
            code,
            text,
            content_type="text/plain; charset=utf-8",
            extra_headers=None,
        ):
            body = text.encode()
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for name, value in (extra_headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _authed(self):
            return self.headers.get("Authorization") in bearer_values

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length == 0:
                return {}
            try:
                return json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                return None

        # Subscription formats and their content types (stage 6).
        SUB_FORMATS = {
            "bundle": "text/plain; charset=utf-8",
            "singbox": "application/json",
            "clash": "text/yaml; charset=utf-8",
        }

        def do_GET(self):
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            if parsed.path == "/health":
                return self._send(200, {"ok": True})
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 2 and parts[0] == "sub":
                # Subscription fetch: the token is the credential.
                fmt = query.get("format", ["bundle"])[0]
                if fmt not in self.SUB_FORMATS:
                    return self._send(400, {"error": "unknown format"})
                code, payload = core.get_subscription(parts[1], fmt)
                if code == 200:
                    # profile-title (stage 6.6): how client apps name
                    # the subscription profile itself — without it
                    # they show the raw token, which reads like a
                    # hash and means nothing to the user.
                    return self._send_text(
                        200,
                        payload,
                        self.SUB_FORMATS[fmt],
                        extra_headers={
                            "profile-title": PROFILE_TITLE_HEADER
                        },
                    )
                return self._send(404, {"error": "not found"})
            if parsed.path == "/eye/edges":
                # The eye's second route, on the eye's credential
                # alone, answered before the general API check: the
                # eye token is not an API token and must not become
                # one by accident.
                if not eye_bearer or \
                        self.headers.get("Authorization") != eye_bearer:
                    return self._send(401, {"error": "unauthorized"})
                code, obj = core.eye_edges()
                return self._send(code, obj)
            if not self._authed():
                return self._send(401, {"error": "unauthorized"})
            if parts == ["events"]:
                code, obj = core.list_events()
                return self._send(code, obj)
            if parts == ["admin", "stats"]:
                code, obj = core.admin_stats()
                return self._send(code, obj)
            if parts == ["admin", "costs"]:
                code, obj = core.list_costs()
                return self._send(code, obj)
            if parts == ["admin", "users"]:
                code, obj = core.list_users()
                return self._send(code, obj)
            if parts == ["admin", "updates"]:
                code, obj = core.updates_status()
                return self._send(code, obj)
            if parts == ["admin", "live"]:
                code, obj = core.live_view()
                return self._send(code, obj)
            if parts == ["admin", "edges"]:
                code, obj = core.admin_edges()
                return self._send(code, obj)
            if parts == ["nodes", "config"]:
                code, obj = core.node_config(query.get("node", [None])[0])
                return self._send(code, obj)
            if parts == ["nodes"]:
                code, obj = core.list_nodes()
                return self._send(code, obj)
            if parts == ["edges"]:
                code, obj = core.list_edges()
                return self._send(code, obj)
            if (
                len(parts) == 3
                and parts[0] == "telegram"
                and parts[1] == "users"
                and parts[2].isdigit()
            ):
                code, obj = core.telegram_state(int(parts[2]))
                return self._send(code, obj)
            if (
                len(parts) == 4
                and parts[0] == "telegram"
                and parts[1] == "users"
                and parts[2].isdigit()
                and parts[3] == "delivery"
            ):
                code, obj = core.telegram_delivery(int(parts[2]))
                return self._send(code, obj)
            if (
                len(parts) == 4
                and parts[0] == "telegram"
                and parts[1] == "users"
                and parts[2].isdigit()
                and parts[3] == "eye-token"
            ):
                # The eye-token handout (stage 9, public eye
                # release). The public app ships tokenless — a
                # token printed inside a published APK would be a
                # published token — so its owner fetches it here,
                # through the bot, and pastes it into the app once.
                # Bound users only: binding is checked through the
                # same state route every telegram path uses, and an
                # unbound account gets the same 404 a stranger gets
                # everywhere else. The value handed over is the
                # handler's own eye credential; the core stores
                # nothing new and learns nothing new.
                code, obj = core.telegram_state(int(parts[2]))
                if code != 200:
                    return self._send(code, obj)
                if not eye_token:
                    return self._send(
                        503, {"error": "eye token not configured"}
                    )
                return self._send(200, {"eye_token": eye_token})
            if len(parts) == 2 and parts[0] == "users" and parts[1].isdigit():
                code, obj = core.get_user(int(parts[1]))
                return self._send(code, obj)
            if (
                len(parts) == 3
                and parts[0] == "users"
                and parts[1].isdigit()
                and parts[2] == "links"
            ):
                code, obj = core.get_links(int(parts[1]))
                return self._send(code, obj)
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            path = urlparse(self.path).path
            parts = [p for p in path.split("/") if p]
            if path == "/eye/report":
                # The eye's route, on the eye's credential alone.
                if eye_bearer is None or \
                        self.headers.get("Authorization") != eye_bearer:
                    return self._send(401, {"error": "unauthorized"})
                body = self._body()
                if body is None:
                    return self._send(400, {"error": "invalid json"})
                edge = body.get("edge")
                reachable = body.get("reachable")
                latency = body.get("latency_ms")
                eye_id = body.get("eye_id")
                if not isinstance(edge, str) or not edge \
                        or not isinstance(reachable, bool):
                    return self._send(
                        400, {"error": "edge and reachable required"})
                if latency is not None and (
                        not isinstance(latency, (int, float))
                        or isinstance(latency, bool)):
                    return self._send(
                        400, {"error": "latency_ms must be a number"})
                if eye_id is not None and (
                        not isinstance(eye_id, str)
                        or not 1 <= len(eye_id) <= 64):
                    return self._send(
                        400, {"error": "eye_id must be a string"
                                       " of 1-64 characters"})
                code, obj = core.eye_report(
                    edge, reachable,
                    None if latency is None else float(latency),
                    eye_id)
                return self._send(code, obj)
            if not self._authed():
                return self._send(401, {"error": "unauthorized"})
            body = self._body()
            if body is None:
                return self._send(400, {"error": "invalid json"})
            if (
                len(parts) == 3
                and parts[0] == "nodes"
                and parts[1].isdigit()
                and parts[2] == "engine"
            ):
                engine = body.get("engine")
                if not isinstance(engine, str):
                    return self._send(400, {"error": "engine required"})
                code, obj = core.set_node_engine(int(parts[1]), engine)
                return self._send(code, obj)
            if path == "/admin/updates/check":
                code, obj = core.check_updates()
                return self._send(code, obj)
            if path == "/admin/costs":
                code, obj = core.add_cost(
                    body.get("label"),
                    body.get("amount_eur"),
                    body.get("period", "monthly"),
                    body.get("renewal_date"),
                    body.get("node_id"),
                )
                return self._send(code, obj)
            if (
                len(parts) == 4
                and parts[0] == "admin"
                and parts[1] == "users"
                and parts[2].isdigit()
                and parts[3] == "revoke"
            ):
                code, obj = core.revoke_user(int(parts[2]))
                return self._send(code, obj)
            if (
                len(parts) == 4
                and parts[0] == "admin"
                and parts[1] == "users"
                and parts[2].isdigit()
                and parts[3] == "flag"
            ):
                code, obj = core.flag_user(
                    int(parts[2]), body.get("reason"))
                return self._send(code, obj)
            if (
                len(parts) == 4
                and parts[0] == "admin"
                and parts[1] == "users"
                and parts[2].isdigit()
                and parts[3] == "unflag"
            ):
                code, obj = core.unflag_user(int(parts[2]))
                return self._send(code, obj)
            if (
                len(parts) == 4
                and parts[0] == "admin"
                and parts[1] == "edges"
                and parts[2].isdigit()
                and parts[3] == "revoke"
            ):
                code, obj = core.revoke_edge(int(parts[2]))
                return self._send(code, obj)
            if path == "/admin/roots":
                name = body.get("display_name")
                if not name:
                    return self._send(400, {"error": "display_name required"})
                code, obj = core.create_root(name)
                return self._send(code, obj)
            if path == "/admin/public-root":
                # Stage 6.5: the public root, created once. The name
                # defaults to «عمومی» ("public") — it is a fixture of
                # the system, not a person.
                name = body.get("display_name") or "عمومی"
                if not isinstance(name, str):
                    return self._send(
                        400, {"error": "display_name must be a string"}
                    )
                code, obj = core.create_public_root(name)
                return self._send(code, obj)
            if path == "/register":
                token = body.get("invite_token")
                name = body.get("display_name")
                if not token or not name:
                    return self._send(
                        400, {"error": "invite_token and display_name required"}
                    )
                code, obj = core.register(token, name)
                return self._send(code, obj)
            if path == "/telegram/register":
                token = body.get("invite_token")
                telegram_id = body.get("telegram_id")
                name = body.get("display_name")
                if (
                    not token
                    or not name
                    or not isinstance(telegram_id, int)
                    or isinstance(telegram_id, bool)
                ):
                    return self._send(
                        400,
                        {
                            "error": "invite_token, telegram_id and"
                            " display_name required"
                        },
                    )
                code, obj = core.telegram_register(token, telegram_id, name)
                return self._send(code, obj)
            if path == "/telegram/register-walkin":
                telegram_id = body.get("telegram_id")
                name = body.get("display_name")
                if (
                    not name
                    or not isinstance(telegram_id, int)
                    or isinstance(telegram_id, bool)
                ):
                    return self._send(
                        400,
                        {
                            "error": "telegram_id and display_name"
                            " required"
                        },
                    )
                code, obj = core.telegram_register_walkin(
                    telegram_id, name
                )
                return self._send(code, obj)
            if path == "/admin/nodes":
                name = body.get("name")
                if not name:
                    return self._send(400, {"error": "name required"})
                segment_id = body.get("segment_id")
                if segment_id is not None and not isinstance(segment_id, int):
                    return self._send(
                        400, {"error": "segment_id must be an integer"}
                    )
                code, obj = core.create_node(name, segment_id)
                return self._send(code, obj)
            if path == "/admin/edges":
                if "name" in body:
                    # Stage 8: register/update a renderable edge.
                    name = body.get("name")
                    host = body.get("host")
                    if not isinstance(name, str) or not name \
                            or not isinstance(host, str) or not host:
                        return self._send(
                            400, {"error": "name and host required"})
                    code, obj = core.upsert_edge(
                        name, host,
                        vless_port=body.get("vless_port"),
                        hysteria2_port=body.get("hysteria2_port"),
                        tuic_port=body.get("tuic_port"),
                        segment=body.get("segment"),
                        role=body.get("role"),
                    )
                    return self._send(code, obj)
                node_id = body.get("node_id")
                address = body.get("address")
                if not isinstance(node_id, int) or not address:
                    return self._send(
                        400, {"error": "node_id and address required"}
                    )
                code, obj = core.register_edge(node_id, address)
                return self._send(code, obj)
            if len(parts) == 4 and parts[:2] == ["admin", "nodes"] \
                    and parts[3] == "draining":
                try:
                    node_id = int(parts[2])
                except ValueError:
                    return self._send(404, {"error": "no such node"})
                draining = body.get("draining")
                if not isinstance(draining, bool):
                    return self._send(
                        400, {"error": "draining must be a boolean"})
                code, obj = core.set_node_draining(node_id, draining)
                return self._send(code, obj)
            if len(parts) == 4 and parts[:2] == ["admin", "edges"] \
                    and parts[3] == "role":
                try:
                    edge_id = int(parts[2])
                except ValueError:
                    return self._send(404, {"error": "no such edge"})
                role = body.get("role")
                if not isinstance(role, str):
                    return self._send(
                        400, {"error": "role required"})
                code, obj = core.set_edge_role(edge_id, role)
                return self._send(code, obj)
            if path == "/edges/stats":
                edge = body.get("edge")
                conns = body.get("connections", [])
                usage = body.get("usage")
                if not edge or not isinstance(conns, list) \
                        or (usage is not None
                            and not isinstance(usage, list)):
                    return self._send(
                        400, {"error": "edge required; connections"
                                      " and usage must be lists"})
                code, obj = core.ingest_edge_stats(edge, conns, usage)
                return self._send(code, obj)
            if path == "/edges/heartbeat":
                edge = body.get("edge")
                target_ok = body.get("target_ok")
                if not isinstance(edge, str) or not edge \
                        or not isinstance(target_ok, bool):
                    return self._send(
                        400, {"error": "edge and target_ok required"})
                code, obj = core.edge_heartbeat(edge, target_ok)
                return self._send(code, obj)
            if path == "/nodes/heartbeat":
                name = body.get("node")
                if not name:
                    return self._send(400, {"error": "node required"})
                engine = body.get("engine")
                if engine is not None and not isinstance(engine, str):
                    return self._send(
                        400, {"error": "engine must be a string"}
                    )
                version = body.get("engine_version")
                if version is not None and not isinstance(version, str):
                    return self._send(
                        400, {"error": "engine_version must be a string"}
                    )
                code, obj = core.node_heartbeat(name, engine, version)
                return self._send(code, obj)
            if path in ("/subscriptions/reset", "/invites/reset"):
                user_id = body.get("user_id")
                if not isinstance(user_id, int):
                    return self._send(400, {"error": "user_id required"})
                if path == "/subscriptions/reset":
                    code, obj = core.reset_subscription(user_id)
                else:
                    code, obj = core.reset_invite(user_id)
                return self._send(code, obj)
            return self._send(404, {"error": "not found"})

    return Handler


def main():
    api_token = os.environ.get("J4M_CORE_TOKEN")
    if not api_token:
        raise SystemExit("J4M_CORE_TOKEN is not set; refusing to start")
    # The bot (stage 5) holds a credential of its own, so it can be
    # revoked without rotating the token the node agents use.
    api_tokens = {api_token}
    bot_token = os.environ.get("J4M_CORE_BOT_TOKEN")
    if bot_token:
        api_tokens.add(bot_token)
    # The panel (stage 7) holds a credential of its own for the same
    # reason: revoking the panel must not disturb the bot or the
    # node agents.
    panel_token = os.environ.get("J4M_CORE_PANEL_TOKEN")
    if panel_token:
        api_tokens.add(panel_token)
    # The edges (concurrency counting) report with a credential of
    # their own on the same terms. Per-edge credentials — one per
    # edge row, revocable from the panel — are the stage-8 form of
    # this; v1 shares one edge credential across the fleet.
    edge_token = os.environ.get("J4M_CORE_EDGE_TOKEN")
    if edge_token:
        api_tokens.add(edge_token)
    # The eye's credential (stage 8) is deliberately NOT an API
    # token: it reaches the one collector route and nothing else.
    eye_token = os.environ.get("J4M_CORE_EYE_TOKEN")
    db_path = os.environ.get("J4M_CORE_DB", "j4m-core.db")
    host = os.environ.get("J4M_CORE_HOST", "127.0.0.1")
    port = int(os.environ.get("J4M_CORE_PORT", "8787"))
    core = Core(db_path)
    # The update watchman's automatic pass (stage 7). Off unless the
    # deployment asks for it: J4M_UPDATE_WATCH_HOURS=6 checks GitHub
    # every six hours, the first one a minute after boot. The manual
    # check through the panel works either way. Judgement about an
    # update — switch, wait, ignore — stays with a human; this only
    # watches.
    watch_hours = float(os.environ.get("J4M_UPDATE_WATCH_HOURS", "0"))
    if watch_hours > 0:
        def _watch():
            time.sleep(60)
            while True:
                try:
                    core.check_updates()
                except Exception:
                    pass  # a failed pass is recorded by the checker
                time.sleep(watch_hours * 3600)
        threading.Thread(target=_watch, daemon=True).start()
    server = ThreadingHTTPServer(
        (host, port), make_handler(core, api_tokens, eye_token))
    print(f"J4M core listening on {host}:{port} (db: {db_path})")
    server.serve_forever()


if __name__ == "__main__":
    main()
