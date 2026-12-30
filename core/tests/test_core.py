#!/usr/bin/env python3
"""End-to-end tests for the J4M core service.

Boots the real core on a local port with a throwaway token and a temp
database, then drives it over HTTP exactly like the bot/panel will.
Standard library only:  python3 -m unittest core.tests.test_core -v
"""

import base64
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from urllib.parse import parse_qs, unquote, urlparse

# Stage 6.6 user codes: five characters, no look-alikes (the alphabet
# in core/j4m_core.py drops 0/O and 1/I/L on purpose).
USER_CODE_RE = re.compile(r"^[ABCDEFGHJKMNPQRSTUVWXYZ23456789]{5}$")

REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
CORE_PY = os.path.join(REPO_ROOT, "core", "j4m_core.py")
TEST_TOKEN = "throwaway-test-token"  # test-only value, never a real secret
BOT_TOKEN = "throwaway-bot-token"  # the bot's own credential, stage 5
# The eye credential this class's core is booted with — the value
# the telegram eye-token route must hand to a bound user, verbatim.
HANDOUT_EYE_TOKEN = "core-test-eye" + "-token"
# Deployment placeholders for the subscription tests: a documentation
# hostname and a format-shaped public value. Never live values.
EDGE_HOST = "edge1.example.invalid"
REALITY_PBK = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
REALITY_SID = "0123456789abcdef"
REALITY_SNI = "www.example.com"
# Stage 4 split: clients connect to the EDGE ports; the node's engine
# listens on the NODE ports behind the edge. They are deliberately
# different here so a leak of node ports into a link fails loudly.
EDGE_PORTS = {"vless": 11443, "hysteria2": 11443, "tuic": 11843}
NODE_PORTS = {"vless": 10443, "hysteria2": 10443, "tuic": 10843}


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


#: Since concurrency counting, a user's config points at their own
#: edge doors, not the shared edge ports: scheme -> door field.
DOOR_FIELDS = {
    "vless": "door_tcp",
    "hysteria2": "door_hy2",
    "tuic": "door_tuic",
}


def door_port(user, scheme):
    return user[DOOR_FIELDS[scheme]]


class CoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp.name, "test-core.db")
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = dict(
            os.environ,
            J4M_CORE_TOKEN=TEST_TOKEN,
            J4M_CORE_BOT_TOKEN=BOT_TOKEN,
            J4M_CORE_DB=cls.db_path,
            J4M_CORE_PORT=str(cls.port),
            J4M_EDGE_HOST=EDGE_HOST,
            J4M_EDGE_VLESS_PORT=str(EDGE_PORTS["vless"]),
            J4M_EDGE_HYSTERIA2_PORT=str(EDGE_PORTS["hysteria2"]),
            J4M_EDGE_TUIC_PORT=str(EDGE_PORTS["tuic"]),
            J4M_NODE_VLESS_PORT=str(NODE_PORTS["vless"]),
            J4M_NODE_HYSTERIA2_PORT=str(NODE_PORTS["hysteria2"]),
            J4M_NODE_TUIC_PORT=str(NODE_PORTS["tuic"]),
            J4M_REALITY_PUBLIC_KEY=REALITY_PBK,
            J4M_REALITY_SHORT_ID=REALITY_SID,
            J4M_REALITY_SERVER_NAME=REALITY_SNI,
            J4M_CORE_EYE_TOKEN=HANDOUT_EYE_TOKEN,
        )
        cls.proc = subprocess.Popen(
            [sys.executable, CORE_PY],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                cls._raw("GET", "/health")
                return
            except OSError:
                if cls.proc.poll() is not None:
                    out = cls.proc.stdout.read().decode()
                    raise RuntimeError(f"core exited early:\n{out}")
                time.sleep(0.1)
        raise RuntimeError("core did not come up in time")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    @classmethod
    def _raw(cls, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(cls.base + path, data=data, method=method)
        if data:
            req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {TEST_TOKEN}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def call_as(self, token, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {token}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def make_root(self, name="Root"):
        code, obj = self.call("POST", "/admin/roots", {"display_name": name})
        self.assertEqual(code, 201, obj)
        return obj

    def fetch_sub(self, token):
        """GET /sub/{token} with no bearer header — the token itself is
        the credential, exactly like a client app fetches it."""
        req = urllib.request.Request(self.base + f"/sub/{token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def fetch_sub_fmt(self, token, fmt):
        """GET /sub/{token}?format=... — raw text, no bearer header."""
        req = urllib.request.Request(
            self.base + f"/sub/{token}?format={fmt}"
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def fetch_sub_full(self, token, fmt=None):
        """GET /sub/{token} keeping the response headers — the
        profile-title assertions (stage 6.6) need them."""
        path = f"/sub/{token}" + (f"?format={fmt}" if fmt else "")
        req = urllib.request.Request(self.base + path)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.headers, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read().decode()

    def credentials_of(self, user_id):
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT * FROM credentials WHERE user_id = ?", (user_id,)
        ).fetchone()
        db.close()
        return dict(row) if row else None

    def decode_bundle(self, text):
        return base64.b64decode(text).decode().split("\n")

    # -- the tests -----------------------------------------------------

    def test_root_creation_returns_two_links(self):
        obj = self.make_root("Root A")
        links = obj["links"]
        self.assertTrue(links["subscription"])
        self.assertTrue(links["invite"])
        self.assertNotEqual(links["subscription"], links["invite"])
        self.assertIsNone(obj["user"]["parent_id"])
        code, got = self.call("GET", f"/users/{obj['user']['id']}/links")
        self.assertEqual(code, 200)
        self.assertEqual(got["links"], links)

    def test_register_via_invite_creates_child_with_right_parent(self):
        root = self.make_root("Root B")
        code, child = self.call(
            "POST",
            "/register",
            {
                "invite_token": root["links"]["invite"],
                "display_name": "Child B",
            },
        )
        self.assertEqual(code, 201, child)
        self.assertEqual(child["user"]["parent_id"], root["user"]["id"])
        self.assertTrue(child["links"]["subscription"])
        self.assertTrue(child["links"]["invite"])

    def test_register_with_bad_invite_fails(self):
        code, obj = self.call(
            "POST",
            "/register",
            {"invite_token": "0" * 32, "display_name": "Nobody"},
        )
        self.assertEqual(code, 400)
        self.assertIn("error", obj)

    def test_invite_reset_old_dies_tree_unchanged(self):
        root = self.make_root("Root C")
        root_id = root["user"]["id"]
        old_invite = root["links"]["invite"]
        code, child = self.call(
            "POST",
            "/register",
            {"invite_token": old_invite, "display_name": "Child C"},
        )
        self.assertEqual(code, 201, child)
        child_id = child["user"]["id"]

        code, reset = self.call("POST", "/invites/reset", {"user_id": root_id})
        self.assertEqual(code, 200, reset)
        self.assertNotEqual(reset["invite"], old_invite)

        # The old invite is dead: registering with it must fail now.
        code, obj = self.call(
            "POST",
            "/register",
            {"invite_token": old_invite, "display_name": "Latecomer"},
        )
        self.assertEqual(code, 400)

        # The existing child kept its parent: the tree did not move.
        code, got = self.call("GET", f"/users/{child_id}")
        self.assertEqual(code, 200)
        self.assertEqual(got["user"]["parent_id"], root_id)

        # The new invite works, and the new child joins the same parent.
        code, child2 = self.call(
            "POST",
            "/register",
            {"invite_token": reset["invite"], "display_name": "Child C2"},
        )
        self.assertEqual(code, 201, child2)
        self.assertEqual(child2["user"]["parent_id"], root_id)

    def test_subscription_reset_kills_old_token(self):
        root = self.make_root("Root D")
        root_id = root["user"]["id"]
        old_sub = root["links"]["subscription"]
        code, reset = self.call(
            "POST", "/subscriptions/reset", {"user_id": root_id}
        )
        self.assertEqual(code, 200, reset)
        self.assertNotEqual(reset["subscription"], old_sub)
        code, got = self.call("GET", f"/users/{root_id}/links")
        self.assertEqual(code, 200)
        self.assertEqual(got["links"]["subscription"], reset["subscription"])
        # The old token is revoked in the database itself.
        db = sqlite3.connect(self.db_path)
        row = db.execute(
            "SELECT status FROM subscriptions WHERE token = ?", (old_sub,)
        ).fetchone()
        db.close()
        self.assertEqual(row[0], "revoked")

    def test_immediate_second_reset_rejected_by_cooldown(self):
        root = self.make_root("Root E")
        root_id = root["user"]["id"]
        code, _ = self.call("POST", "/subscriptions/reset", {"user_id": root_id})
        self.assertEqual(code, 200)
        code, obj = self.call(
            "POST", "/subscriptions/reset", {"user_id": root_id}
        )
        self.assertEqual(code, 429)
        self.assertEqual(obj["error"], "reset cooldown")
        self.assertGreater(obj["retry_after_seconds"], 0)

    def test_mutations_write_event_rows(self):
        root = self.make_root("Root F")
        root_id = root["user"]["id"]
        self.call(
            "POST",
            "/register",
            {
                "invite_token": root["links"]["invite"],
                "display_name": "Child F",
            },
        )
        self.call("POST", "/subscriptions/reset", {"user_id": root_id})
        self.call("POST", "/invites/reset", {"user_id": root_id})
        code, obj = self.call("GET", "/events")
        self.assertEqual(code, 200)
        kinds = [e["kind"] for e in obj["events"]]
        for expected in (
            "root_created",
            "user_registered",
            "subscription_reset",
            "invite_reset",
        ):
            self.assertIn(expected, kinds)
        # And the rows are really in the database, not just in memory.
        db = sqlite3.connect(self.db_path)
        count = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        db.close()
        self.assertEqual(count, len(obj["events"]))
        self.assertGreaterEqual(count, 4)

    # -- stage 2: credentials and subscription serving -----------------

    def test_credentials_minted_at_creation_and_unique_per_user(self):
        a = self.make_root("Root G")
        b = self.make_root("Root H")
        ca = self.credentials_of(a["user"]["id"])
        cb = self.credentials_of(b["user"]["id"])
        self.assertIsNotNone(ca)
        self.assertIsNotNone(cb)
        self.assertNotEqual(ca["vless_uuid"], cb["vless_uuid"])
        self.assertNotEqual(ca["tuic_uuid"], cb["tuic_uuid"])
        self.assertNotEqual(
            ca["hysteria2_password"], cb["hysteria2_password"]
        )

    def test_subscription_serves_three_consistent_links(self):
        root = self.make_root("Root I")
        user_id = root["user"]["id"]
        creds = self.credentials_of(user_id)
        code, text = self.fetch_sub(root["links"]["subscription"])
        self.assertEqual(code, 200)
        links = self.decode_bundle(text)
        self.assertEqual(len(links), 3)
        by_scheme = {}
        for link in links:
            parts = urlparse(link)
            by_scheme[parts.scheme] = parts
            self.assertEqual(parts.hostname, EDGE_HOST)

        # Every link points at the EDGE — at the user's own doors
        # there — and only there: the node's own listen ports
        # appear in no link, ever.
        for scheme, parts in by_scheme.items():
            self.assertEqual(
                parts.port, door_port(root["user"], scheme), scheme)
            self.assertNotEqual(parts.port, NODE_PORTS[scheme], scheme)

        vless = by_scheme["vless"]
        self.assertEqual(unquote(vless.username), creds["vless_uuid"])
        q = {k: v[0] for k, v in parse_qs(vless.query).items()}
        self.assertEqual(q["security"], "reality")
        self.assertEqual(q["pbk"], REALITY_PBK)
        self.assertEqual(q["sid"], REALITY_SID)
        self.assertEqual(q["sni"], REALITY_SNI)
        # Fix 2 (30 Dec 2026): no flow parameter — plain
        # VLESS+REALITY is the recipe now.
        self.assertNotIn("flow", q)

        hy2 = by_scheme["hysteria2"]
        self.assertEqual(
            unquote(hy2.username), creds["hysteria2_password"]
        )

        tuic = by_scheme["tuic"]
        self.assertEqual(unquote(tuic.username), creds["tuic_uuid"])
        self.assertEqual(unquote(tuic.password), creds["tuic_password"])

    def test_subscription_unknown_token_serves_nothing(self):
        code, _ = self.fetch_sub("f" * 32)
        self.assertEqual(code, 404)

    def test_subscription_reset_old_404s_new_serves_same_identity(self):
        root = self.make_root("Root J")
        user_id = root["user"]["id"]
        old_token = root["links"]["subscription"]
        creds_before = self.credentials_of(user_id)

        code, reset = self.call(
            "POST", "/subscriptions/reset", {"user_id": user_id}
        )
        self.assertEqual(code, 200, reset)
        new_token = reset["subscription"]
        self.assertNotEqual(new_token, old_token)

        code, _ = self.fetch_sub(old_token)
        self.assertEqual(code, 404)

        code, text = self.fetch_sub(new_token)
        self.assertEqual(code, 200)
        links = self.decode_bundle(text)
        vless = urlparse(links[0])
        # The door changed; the user's engine identity did not.
        self.assertEqual(
            unquote(vless.username), creds_before["vless_uuid"]
        )
        self.assertEqual(
            self.credentials_of(user_id)["vless_uuid"],
            creds_before["vless_uuid"],
        )

    # -- stage 3: node-facing routes ------------------------------------

    def test_node_config_lists_active_users_credentials(self):
        root = self.make_root("Root K")
        code, child = self.call(
            "POST",
            "/register",
            {
                "invite_token": root["links"]["invite"],
                "display_name": "Child K",
            },
        )
        self.assertEqual(code, 201, child)
        code, cfg = self.call("GET", "/nodes/config")
        self.assertEqual(code, 200)
        uuids = {u["vless_uuid"] for u in cfg["users"]}
        self.assertIn(
            self.credentials_of(root["user"]["id"])["vless_uuid"], uuids
        )
        self.assertIn(
            self.credentials_of(child["user"]["id"])["vless_uuid"], uuids
        )
        for u in cfg["users"]:
            self.assertTrue(u["hysteria2_password"])
            self.assertTrue(u["tuic_uuid"])
            self.assertTrue(u["tuic_password"])
        # Deployment values match what subscription links are made from,
        # and the REALITY private key is never served to anyone.
        self.assertEqual(cfg["edge"]["host"], EDGE_HOST)
        self.assertEqual(cfg["edge"]["vless_port"], EDGE_PORTS["vless"])
        self.assertEqual(cfg["edge"]["tuic_port"], EDGE_PORTS["tuic"])
        # The engine binds the listen ports, not the edge ports.
        self.assertEqual(cfg["listen"]["vless_port"], NODE_PORTS["vless"])
        self.assertEqual(
            cfg["listen"]["hysteria2_port"], NODE_PORTS["hysteria2"]
        )
        self.assertEqual(cfg["listen"]["tuic_port"], NODE_PORTS["tuic"])
        self.assertEqual(cfg["reality"]["server_name"], REALITY_SNI)
        self.assertEqual(cfg["reality"]["short_id"], REALITY_SID)
        self.assertNotIn("private", json.dumps(cfg).lower())
        # Fix 1 groundwork: the WS shape is OFF by default — the
        # node config says so, and no path leaks while disarmed.
        self.assertEqual(cfg["ws"]["enabled"], False)
        self.assertEqual(cfg["ws"]["path"], "")

    def test_node_heartbeat_writes_event(self):
        code, obj = self.call(
            "POST", "/nodes/heartbeat", {"node": "test-node-1"}
        )
        self.assertEqual(code, 200, obj)
        code, obj = self.call("GET", "/events")
        self.assertEqual(code, 200)
        beats = [
            e
            for e in obj["events"]
            if e["kind"] == "node_heartbeat"
            and e["payload"].get("node") == "test-node-1"
        ]
        self.assertTrue(beats)

    # -- stage 4: node/edge inventory -----------------------------------

    def test_register_node_and_edge_inventory(self):
        code, obj = self.call(
            "POST", "/admin/nodes", {"name": "node-inventory"}
        )
        self.assertEqual(code, 201, obj)
        node_id = obj["node"]["id"]

        code, obj = self.call(
            "POST",
            "/admin/edges",
            {"node_id": node_id, "address": EDGE_HOST},
        )
        self.assertEqual(code, 201, obj)
        self.assertEqual(obj["edge"]["node_id"], node_id)
        self.assertEqual(obj["edge"]["address"], EDGE_HOST)
        self.assertEqual(obj["edge"]["status"], "active")

        code, obj = self.call("GET", "/edges")
        self.assertEqual(code, 200)
        mine = [e for e in obj["edges"] if e["node_id"] == node_id]
        self.assertEqual(len(mine), 1)

        code, obj = self.call("GET", "/nodes")
        self.assertEqual(code, 200)
        self.assertIn(node_id, [n["id"] for n in obj["nodes"]])

        code, obj = self.call("GET", "/events")
        kinds = [e["kind"] for e in obj["events"]]
        self.assertIn("node_registered", kinds)
        self.assertIn("edge_registered", kinds)

    def test_register_edge_for_unknown_node_fails(self):
        code, obj = self.call(
            "POST",
            "/admin/edges",
            {"node_id": 999999, "address": EDGE_HOST},
        )
        self.assertEqual(code, 400)
        self.assertIn("error", obj)

    # -- stage 5: Telegram binding ---------------------------------------

    def test_telegram_register_binds_child_of_invite_owner(self):
        root = self.make_root("Root TG1")
        tid = 910001
        code, obj = self.call(
            "POST",
            "/telegram/register",
            {
                "invite_token": root["links"]["invite"],
                "telegram_id": tid,
                "display_name": "TG Child 1",
            },
        )
        self.assertEqual(code, 201, obj)
        self.assertEqual(obj["user"]["parent_id"], root["user"]["id"])
        self.assertEqual(obj["user"]["telegram_id"], tid)
        self.assertTrue(obj["links"]["subscription"])
        self.assertTrue(obj["links"]["invite"])

        # State by telegram id returns the same user and live links.
        code, state = self.call("GET", f"/telegram/users/{tid}")
        self.assertEqual(code, 200, state)
        self.assertEqual(state["user"]["id"], obj["user"]["id"])
        self.assertEqual(state["links"], obj["links"])

        code, events = self.call("GET", "/events")
        kinds = [e["kind"] for e in events["events"]]
        self.assertIn("telegram_registered", kinds)

    def test_telegram_register_second_bind_conflicts(self):
        root = self.make_root("Root TG2")
        tid = 910002
        body = {
            "invite_token": root["links"]["invite"],
            "telegram_id": tid,
            "display_name": "TG Child 2",
        }
        code, first = self.call("POST", "/telegram/register", body)
        self.assertEqual(code, 201, first)
        # Same Telegram account, another live invite: still a conflict,
        # and no second user is minted for the same account.
        other = self.make_root("Root TG2b")
        body2 = dict(body, invite_token=other["links"]["invite"])
        code, obj = self.call("POST", "/telegram/register", body2)
        self.assertEqual(code, 409, obj)
        self.assertEqual(obj["user_id"], first["user"]["id"])
        code, state = self.call("GET", f"/telegram/users/{tid}")
        self.assertEqual(state["user"]["id"], first["user"]["id"])

    def test_telegram_register_bad_invite_fails(self):
        code, obj = self.call(
            "POST",
            "/telegram/register",
            {
                "invite_token": "0" * 32,
                "telegram_id": 910003,
                "display_name": "Nobody",
            },
        )
        self.assertEqual(code, 400)
        code, _ = self.call("GET", "/telegram/users/910003")
        self.assertEqual(code, 404)

    def test_telegram_state_unknown_is_404(self):
        code, obj = self.call("GET", "/telegram/users/987654321")
        self.assertEqual(code, 404)
        self.assertIn("error", obj)

    # -- stage 9: subscription delivery (the bot's second road) --------
    # A subscription URL hangs off one edge's address, and an update
    # travels that same address: when the edge dies for a user, the
    # update dies with it (proven live, 29 Dec 2026). The delivery
    # endpoint hands the bot the user's CURRENT render plus the ONE
    # edge the subscription is spelled on — the segment's assigned
    # (active) edge. Amir's rule (29 Dec 2026): one link, active
    # edge only; standby edges are never spelled to a user.

    def bind_for_delivery(self, tid, root_name):
        root = self.make_root(root_name)
        code, obj = self.call(
            "POST",
            "/telegram/register",
            {
                "invite_token": root["links"]["invite"],
                "telegram_id": tid,
                "display_name": "Delivery User",
            },
        )
        self.assertEqual(code, 201, obj)
        return obj

    def test_telegram_delivery_unknown_is_404(self):
        code, obj = self.call("GET", "/telegram/users/987654322/delivery")
        self.assertEqual(code, 404)
        self.assertIn("error", obj)

    def test_telegram_delivery_requires_auth(self):
        code, _ = self.call_as(
            "throwaway-garbage-token",
            "GET",
            "/telegram/users/910101/delivery",
        )
        self.assertEqual(code, 401)

    def test_telegram_delivery_matches_the_live_render(self):
        obj = self.bind_for_delivery(910101, "Root DL1")
        token = obj["links"]["subscription"]
        code, delivery = self.call_as(
            BOT_TOKEN, "GET", "/telegram/users/910101/delivery"
        )
        self.assertEqual(code, 200, delivery)
        self.assertEqual(delivery["user"]["id"], obj["user"]["id"])
        self.assertEqual(delivery["subscription"], token)
        # The configs are the core's current render, line for line:
        # exactly what a subscription fetch serves right now.
        code, bundle64 = self.fetch_sub(token)
        self.assertEqual(code, 200)
        self.assertTrue(delivery["configs"])
        self.assertEqual(delivery["configs"], self.decode_bundle(bundle64))
        # The segment's assigned edge is the one spelled host —
        # exactly one, and the very host the configs render
        # against (a sibling test may have rotated the assignment;
        # the rule is the identity, not a fixed address).
        hosts = [e["host"] for e in delivery["edges"]]
        self.assertEqual(len(hosts), 1)
        self.assertIn(f"@{hosts[0]}", delivery["configs"][0])

    def test_telegram_delivery_spells_only_the_assigned_edge(self):
        obj = self.bind_for_delivery(910102, "Root DL2")
        token = obj["links"]["subscription"]
        # A second edge registers as standby; the delivery must
        # still carry ONLY the assigned (active) edge's host —
        # one subscription, one address (Amir's rule, 29 Dec
        # 2026). The standby is rotation stock, never spelled.
        code, edge = self.call("POST", "/admin/edges", {
            "name": "edge-two", "host": "198.51.100.7",
            "vless_port": 443, "hysteria2_port": 443,
            "tuic_port": 8443, "segment": "green", "role": "standby"})
        self.assertIn(code, (200, 201), edge)
        code, delivery = self.call(
            "GET", "/telegram/users/910102/delivery")
        self.assertEqual(code, 200, delivery)
        self.assertEqual(delivery["subscription"], token)
        hosts = [e["host"] for e in delivery["edges"]]
        self.assertEqual(len(hosts), 1)
        self.assertIn(f"@{hosts[0]}", delivery["configs"][0])
        self.assertNotIn("198.51.100.7", hosts)

    def test_telegram_delivery_follows_the_current_assignment(self):
        # Promote a standby edge: the delivered configs must point
        # at the NEW active edge — the delivery is the current
        # render, never a cached one.
        obj = self.bind_for_delivery(910103, "Root DL3")
        token = obj["links"]["subscription"]
        code, edge = self.call("POST", "/admin/edges", {
            "name": "edge-three", "host": "203.0.113.9",
            "vless_port": 443, "hysteria2_port": 443,
            "tuic_port": 8443, "segment": "green", "role": "standby"})
        self.assertIn(code, (200, 201), edge)
        code, obj2 = self.call(
            "POST", f"/admin/edges/{edge['edge']['id']}/role",
            {"role": "active"})
        self.assertEqual(code, 200, obj2)
        code, delivery = self.call(
            "GET", "/telegram/users/910103/delivery")
        self.assertEqual(code, 200, delivery)
        for link in delivery["configs"]:
            self.assertIn("@203.0.113.9", link)
        code, bundle64 = self.fetch_sub(token)
        self.assertEqual(delivery["configs"], self.decode_bundle(bundle64))
        # The one spelled edge is the segment's new assignment.
        self.assertEqual(
            [e["host"] for e in delivery["edges"]], ["203.0.113.9"]
        )

    # -- stage 9: the eye-token handout (public eye release) -----------
    # The published eye app ships with no token inside it; its
    # owner — a registered user — fetches the token through the bot
    # and pastes it into the app once. The route that feeds the bot
    # answers bound users only, behind the same API-token guard as
    # every telegram route.

    def test_telegram_eye_token_unknown_is_404(self):
        code, obj = self.call("GET", "/telegram/users/987654323/eye-token")
        self.assertEqual(code, 404)
        self.assertIn("error", obj)
        self.assertNotIn("eye_token", obj)

    def test_telegram_eye_token_requires_auth(self):
        code, _ = self.call_as(
            "throwaway-garbage-token",
            "GET",
            "/telegram/users/910104/eye-token",
        )
        self.assertEqual(code, 401)

    def test_telegram_eye_token_handed_to_bound_user(self):
        self.bind_for_delivery(910104, "Root ET1")
        code, obj = self.call_as(
            BOT_TOKEN, "GET", "/telegram/users/910104/eye-token"
        )
        self.assertEqual(code, 200, obj)
        # The very credential the core itself was booted with —
        # the same one the eye's own routes demand.
        self.assertEqual(obj["eye_token"], HANDOUT_EYE_TOKEN)

    # -- stage 6.5: two zones (green tree / yellow walk-ins) -------------

    def test_stage65_tree_users_are_green(self):
        root = self.make_root("Root 65G")
        self.assertEqual(root["user"]["segment"], "green")
        self.assertEqual(root["user"]["is_public_root"], 0)
        tid = 910066
        code, child = self.call(
            "POST",
            "/telegram/register",
            {
                "invite_token": root["links"]["invite"],
                "telegram_id": tid,
                "display_name": "Green Child",
            },
        )
        self.assertEqual(code, 201, child)
        self.assertEqual(child["user"]["segment"], "green")
        self.assertEqual(child["user"]["parent_id"], root["user"]["id"])
        # The state endpoint exposes the segment too.
        code, state = self.call("GET", f"/telegram/users/{tid}")
        self.assertEqual(code, 200, state)
        self.assertEqual(state["user"]["segment"], "green")

    def test_stage65_walkin_closed_until_public_root_then_fallback(self):
        tid = 910065
        # No public root yet: the public door is closed, and nobody
        # is minted by knocking on it.
        code, obj = self.call(
            "POST",
            "/telegram/register-walkin",
            {"telegram_id": tid, "display_name": "Early Walker"},
        )
        self.assertEqual(code, 503, obj)
        code, _ = self.call("GET", f"/telegram/users/{tid}")
        self.assertEqual(code, 404)

        # Create the public root — once. A second call returns the
        # same root instead of minting another public door.
        code, pub = self.call(
            "POST", "/admin/public-root", {"display_name": "عمومی"}
        )
        self.assertEqual(code, 201, pub)
        self.assertTrue(pub["created"])
        self.assertEqual(pub["user"]["is_public_root"], 1)
        self.assertIsNone(pub["user"]["parent_id"])
        code, again = self.call(
            "POST", "/admin/public-root", {"display_name": "عمومی"}
        )
        self.assertEqual(code, 200, again)
        self.assertFalse(again["created"])
        self.assertEqual(again["user"]["id"], pub["user"]["id"])

        # Now the walk-in lands: yellow segment, child of the public
        # root, Telegram bound, both links minted.
        code, walkin = self.call(
            "POST",
            "/telegram/register-walkin",
            {"telegram_id": tid, "display_name": "Walker"},
        )
        self.assertEqual(code, 201, walkin)
        self.assertEqual(walkin["user"]["segment"], "yellow")
        self.assertEqual(walkin["user"]["parent_id"], pub["user"]["id"])
        self.assertEqual(walkin["user"]["telegram_id"], tid)
        self.assertTrue(walkin["links"]["subscription"])
        self.assertTrue(walkin["links"]["invite"])
        code, state = self.call("GET", f"/telegram/users/{tid}")
        self.assertEqual(code, 200, state)
        self.assertEqual(state["user"]["segment"], "yellow")
        self.assertEqual(state["links"], walkin["links"])

        # This core has no J4M_EDGE_YELLOW_* configured, so the
        # yellow subscription falls back to the default edge HOST —
        # the host falls back field-by-field; the ports are the
        # walk-in's own doors, as for every user.
        code, text = self.fetch_sub(walkin["links"]["subscription"])
        self.assertEqual(code, 200)
        links = self.decode_bundle(text)
        self.assertEqual(len(links), 3)
        for link in links:
            parts = urlparse(link)
            self.assertEqual(parts.hostname, EDGE_HOST)
            self.assertEqual(
                parts.port, door_port(walkin["user"], parts.scheme))

        # The same Telegram account cannot walk in twice.
        code, obj = self.call(
            "POST",
            "/telegram/register-walkin",
            {"telegram_id": tid, "display_name": "Walker Again"},
        )
        self.assertEqual(code, 409, obj)
        self.assertEqual(obj["user_id"], walkin["user"]["id"])

        code, events = self.call("GET", "/events")
        kinds = [e["kind"] for e in events["events"]]
        self.assertIn("public_root_created", kinds)
        self.assertIn("telegram_registered_walkin", kinds)

    def test_stage65_zone_is_inherited_down_the_tree(self):
        # Owner's correction (28 Dec 2026, 20:03): the zone comes
        # from the tree's root and is inherited at any depth — it is
        # NOT chosen by which door a user entered through. Yellow is
        # a full tree: parents, branches, invite chains.
        code, pub = self.call(
            "POST", "/admin/public-root", {"display_name": "عمومی"}
        )
        self.assertIn(code, (200, 201), pub)
        # The public root itself is yellow; manual roots are green.
        self.assertEqual(pub["user"]["segment"], "yellow")

        code, walkin = self.call(
            "POST",
            "/telegram/register-walkin",
            {"telegram_id": 910070, "display_name": "Yellow Parent"},
        )
        self.assertEqual(code, 201, walkin)
        self.assertEqual(walkin["user"]["segment"], "yellow")

        # Child of the walk-in, through the walk-in's own invite:
        # yellow — the invite door does not wash the zone off.
        code, child = self.call(
            "POST",
            "/telegram/register",
            {
                "invite_token": walkin["links"]["invite"],
                "telegram_id": 910071,
                "display_name": "Yellow Child",
            },
        )
        self.assertEqual(code, 201, child)
        self.assertEqual(child["user"]["segment"], "yellow")
        self.assertEqual(
            child["user"]["parent_id"], walkin["user"]["id"]
        )

        # Grandchild, through the child's invite via plain /register:
        # still yellow, parented on the child.
        code, grandchild = self.call(
            "POST",
            "/register",
            {
                "invite_token": child["links"]["invite"],
                "display_name": "Yellow Grandchild",
            },
        )
        self.assertEqual(code, 201, grandchild)
        self.assertEqual(grandchild["user"]["segment"], "yellow")
        self.assertEqual(
            grandchild["user"]["parent_id"], child["user"]["id"]
        )

        # The green tree is untouched by all of this: a manual root's
        # chain stays green at the same depths.
        green = self.make_root("Root 65Inherit")
        self.assertEqual(green["user"]["segment"], "green")
        code, gchild = self.call(
            "POST",
            "/register",
            {
                "invite_token": green["links"]["invite"],
                "display_name": "Green Child",
            },
        )
        self.assertEqual(code, 201, gchild)
        self.assertEqual(gchild["user"]["segment"], "green")
        code, ggrandchild = self.call(
            "POST",
            "/register",
            {
                "invite_token": gchild["links"]["invite"],
                "display_name": "Green Grandchild",
            },
        )
        self.assertEqual(code, 201, ggrandchild)
        self.assertEqual(ggrandchild["user"]["segment"], "green")

    def test_bot_token_authenticates_and_garbage_does_not(self):
        # The bot's own credential works on the internal API...
        code, obj = self.call_as(BOT_TOKEN, "GET", "/events")
        self.assertEqual(code, 200, obj)
        # ...and a wrong credential is still rejected.
        code, obj = self.call_as("not-a-real-token", "GET", "/events")
        self.assertEqual(code, 401)

    # -- stage 6: engine toggle + multi-format subscriptions -------------

    def test_stage6_engine_toggle_and_formats(self):
        root = self.make_root("Root S6")
        user_id = root["user"]["id"]
        token = root["links"]["subscription"]
        creds = self.credentials_of(user_id)

        # Default engine (sing-box, the front engine): three links.
        code, text = self.fetch_sub(token)
        self.assertEqual(code, 200)
        self.assertEqual(len(self.decode_bundle(text)), 3)
        code, cfg = self.call("GET", "/nodes/config")
        self.assertEqual(cfg["engine"], "singbox")

        # The active engine is the first registered node's; make sure
        # one exists, then toggle THAT node.
        code, nodes = self.call("GET", "/nodes")
        if not nodes["nodes"]:
            code, obj = self.call(
                "POST", "/admin/nodes", {"name": "node-s6"}
            )
            self.assertEqual(code, 201, obj)
            code, nodes = self.call("GET", "/nodes")
        node_id = nodes["nodes"][0]["id"]
        try:
            code, obj = self.call(
                "POST", f"/nodes/{node_id}/engine", {"engine": "xray"}
            )
            self.assertEqual(code, 200, obj)
            self.assertEqual(obj["node"]["engine"], "xray")
            code, cfg = self.call("GET", "/nodes/config")
            self.assertEqual(cfg["engine"], "xray")
            code, cfg = self.call(
                "GET", f"/nodes/config?node={nodes['nodes'][0]['name']}"
            )
            self.assertEqual(cfg["engine"], "xray")

            # Same permanent token, same identity — one link now,
            # because xray serves VLESS and nothing else.
            code, text = self.fetch_sub(token)
            self.assertEqual(code, 200)
            links = self.decode_bundle(text)
            self.assertEqual(len(links), 1)
            vless = urlparse(links[0])
            self.assertEqual(vless.scheme, "vless")
            self.assertEqual(unquote(vless.username), creds["vless_uuid"])
            self.assertEqual(vless.hostname, EDGE_HOST)
            self.assertEqual(vless.port, root["user"]["door_tcp"])

            # Multi-format output follows the same engine set.
            code, text = self.fetch_sub_fmt(token, "singbox")
            self.assertEqual(code, 200)
            client = json.loads(text)
            types = {o["type"] for o in client["outbounds"]}
            self.assertIn("vless", types)
            self.assertNotIn("hysteria2", types)
            self.assertNotIn("tuic", types)
            vless_out = next(
                o for o in client["outbounds"] if o["type"] == "vless"
            )
            self.assertEqual(vless_out["server"], EDGE_HOST)
            self.assertEqual(
                vless_out["server_port"], root["user"]["door_tcp"])
            self.assertEqual(vless_out["uuid"], creds["vless_uuid"])

            code, text = self.fetch_sub_fmt(token, "clash")
            self.assertEqual(code, 200)
            self.assertIn("type: vless", text)
            self.assertIn(creds["vless_uuid"], text)
            self.assertIn(EDGE_HOST, text)
            self.assertNotIn("hysteria2", text)
            self.assertNotIn("tuic", text)
        finally:
            # Restore the front engine whatever happened above: other
            # tests share this core and expect three-link bundles.
            self.call(
                "POST", f"/nodes/{node_id}/engine", {"engine": "singbox"}
            )
        code, text = self.fetch_sub(token)
        self.assertEqual(code, 200)
        self.assertEqual(len(self.decode_bundle(text)), 3)

        code, events = self.call("GET", "/events")
        kinds = [e["kind"] for e in events["events"]]
        self.assertIn("node_engine_changed", kinds)

    def test_stage6_formats_on_singbox_carry_all_protocols(self):
        root = self.make_root("Root S6F")
        creds = self.credentials_of(root["user"]["id"])
        token = root["links"]["subscription"]

        code, text = self.fetch_sub_fmt(token, "singbox")
        self.assertEqual(code, 200)
        client = json.loads(text)
        types = {o["type"] for o in client["outbounds"]}
        self.assertTrue({"vless", "hysteria2", "tuic"} <= types)
        for outbound in client["outbounds"]:
            if "server" in outbound:
                # Only the edge endpoint, in every outbound.
                self.assertEqual(outbound["server"], EDGE_HOST)
        self.assertEqual(client["route"]["final"], "proxy")

        code, text = self.fetch_sub_fmt(token, "clash")
        self.assertEqual(code, 200)
        self.assertNotIn("\t", text)
        self.assertIn(creds["vless_uuid"], text)
        self.assertIn(creds["tuic_uuid"], text)
        self.assertIn(EDGE_HOST, text)
        self.assertIn("MATCH,J4M", text)

        code, _ = self.fetch_sub_fmt(token, "xml")
        self.assertEqual(code, 400)

    def test_stage6_engine_toggle_validation(self):
        code, obj = self.call(
            "POST", "/nodes/999999/engine", {"engine": "xray"}
        )
        self.assertEqual(code, 404)
        code, nodes = self.call("GET", "/nodes")
        if nodes["nodes"]:
            node_id = nodes["nodes"][0]["id"]
            code, obj = self.call(
                "POST", f"/nodes/{node_id}/engine", {"engine": "openvpn"}
            )
            self.assertEqual(code, 400)
            self.assertIn("error", obj)

    def test_stage6_heartbeat_records_engine(self):
        code, obj = self.call(
            "POST",
            "/nodes/heartbeat",
            {"node": "s6-node", "engine": "xray"},
        )
        self.assertEqual(code, 200, obj)
        code, obj = self.call("GET", "/events")
        beats = [
            e
            for e in obj["events"]
            if e["kind"] == "node_heartbeat"
            and e["payload"].get("node") == "s6-node"
        ]
        self.assertTrue(beats)
        self.assertEqual(beats[-1]["payload"].get("engine"), "xray")

    def test_unauthorized_is_rejected(self):
        req = urllib.request.Request(self.base + "/events", method="GET")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.fail(f"expected 401, got {resp.status}")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 401)

    # -- stage 6.6: user codes and display names -------------------------

    def test_stage66_codes_minted_unique_exposed_and_stable(self):
        a = self.make_root("Root 66A")
        b = self.make_root("Root 66B")
        code_a = a["user"]["user_code"]
        code_b = b["user"]["user_code"]
        self.assertIsNotNone(USER_CODE_RE.match(code_a), code_a)
        self.assertIsNotNone(USER_CODE_RE.match(code_b), code_b)
        self.assertNotEqual(code_a, code_b)
        # Exposed in user state, and the same every time it is read.
        code, got = self.call("GET", f"/users/{a['user']['id']}")
        self.assertEqual(code, 200)
        self.assertEqual(got["user"]["user_code"], code_a)
        # A child gets a code of its own — not its parent's.
        code, child = self.call(
            "POST",
            "/register",
            {
                "invite_token": a["links"]["invite"],
                "display_name": "Child 66A",
            },
        )
        self.assertEqual(code, 201, child)
        self.assertIsNotNone(
            USER_CODE_RE.match(child["user"]["user_code"])
        )
        self.assertNotEqual(child["user"]["user_code"], code_a)

    def test_stage66_names_on_links_and_in_both_formats(self):
        root = self.make_root("Root 66N")
        user_code = root["user"]["user_code"]
        token = root["links"]["subscription"]
        expected = {
            f"J4M · VLESS · {user_code}",
            f"J4M · HYSTERIA2 · {user_code}",
            f"J4M · TUIC · {user_code}",
        }
        code, text = self.fetch_sub(token)
        self.assertEqual(code, 200)
        links = self.decode_bundle(text)
        names = {unquote(urlparse(link).fragment) for link in links}
        self.assertEqual(names, expected)
        # The user's real (display) name is in none of them.
        for name in names:
            self.assertNotIn("Root 66N", name)
        # sing-box JSON: the outbound tags are the same names.
        code, text = self.fetch_sub_fmt(token, "singbox")
        self.assertEqual(code, 200)
        client = json.loads(text)
        tags = {
            o["tag"]
            for o in client["outbounds"]
            if o["type"] in ("vless", "hysteria2", "tuic")
        }
        self.assertEqual(tags, expected)
        # Clash YAML: the proxy names are the same names (the YAML
        # renderer double-quotes them, JSON-style).
        code, text = self.fetch_sub_fmt(token, "clash")
        self.assertEqual(code, 200)
        for name in expected:
            self.assertIn(json.dumps(name), text)

    def test_stage66_profile_title_header_on_every_format(self):
        root = self.make_root("Root 66T")
        token = root["links"]["subscription"]
        for fmt in (None, "singbox", "clash"):
            status, headers, _ = self.fetch_sub_full(token, fmt)
            self.assertEqual(status, 200, fmt)
            title = headers.get("profile-title")
            self.assertIsNotNone(title, fmt)
            raw = (
                title[len("base64:"):]
                if title.startswith("base64:")
                else title
            )
            self.assertEqual(base64.b64decode(raw).decode(), "J4M")
        # A dead token still serves nothing, titled or not.
        status, _, _ = self.fetch_sub_full("f" * 32)
        self.assertEqual(status, 404)


class Stage65YellowEdgeTest(unittest.TestCase):
    """Stage 6.5 with J4M_EDGE_YELLOW_* configured: yellow traffic
    must render through the YELLOW edge endpoint while green keeps
    the default one. Boots its own core (the main class's core has
    no yellow env, which is exactly the fallback case it proves)."""

    YELLOW_HOST = "edge-yellow.example.invalid"
    YELLOW_PORTS = {"vless": 12443, "hysteria2": 12443, "tuic": 12843}

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = dict(
            os.environ,
            J4M_CORE_TOKEN=TEST_TOKEN,
            J4M_CORE_BOT_TOKEN=BOT_TOKEN,
            J4M_CORE_DB=os.path.join(cls.tmp.name, "test-core.db"),
            J4M_CORE_PORT=str(cls.port),
            J4M_EDGE_HOST=EDGE_HOST,
            J4M_EDGE_VLESS_PORT=str(EDGE_PORTS["vless"]),
            J4M_EDGE_HYSTERIA2_PORT=str(EDGE_PORTS["hysteria2"]),
            J4M_EDGE_TUIC_PORT=str(EDGE_PORTS["tuic"]),
            J4M_EDGE_YELLOW_HOST=cls.YELLOW_HOST,
            J4M_EDGE_YELLOW_VLESS_PORT=str(cls.YELLOW_PORTS["vless"]),
            J4M_EDGE_YELLOW_HYSTERIA2_PORT=str(
                cls.YELLOW_PORTS["hysteria2"]
            ),
            J4M_EDGE_YELLOW_TUIC_PORT=str(cls.YELLOW_PORTS["tuic"]),
            J4M_REALITY_PUBLIC_KEY=REALITY_PBK,
            J4M_REALITY_SHORT_ID=REALITY_SID,
            J4M_REALITY_SERVER_NAME=REALITY_SNI,
        )
        cls.proc = subprocess.Popen(
            [sys.executable, CORE_PY],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                req = urllib.request.Request(cls.base + "/health")
                with urllib.request.urlopen(req, timeout=2):
                    break
            except OSError:
                if cls.proc.poll() is not None:
                    out = cls.proc.stdout.read().decode()
                    raise RuntimeError(f"core exited early:\n{out}")
                time.sleep(0.1)
        else:
            raise RuntimeError("core did not come up in time")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {TEST_TOKEN}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def fetch_sub(self, token, fmt=None):
        path = f"/sub/{token}" + (f"?format={fmt}" if fmt else "")
        req = urllib.request.Request(self.base + path)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def ensure_public_root(self):
        code, pub = self.call(
            "POST", "/admin/public-root", {"display_name": "عمومی"}
        )
        self.assertIn(code, (200, 201), pub)
        return pub["user"]

    def walkin(self, tid, name="Walker"):
        code, obj = self.call(
            "POST",
            "/telegram/register-walkin",
            {"telegram_id": tid, "display_name": name},
        )
        self.assertEqual(code, 201, obj)
        return obj

    def test_walkin_subscription_points_at_yellow_edge(self):
        pub = self.ensure_public_root()
        walkin = self.walkin(920001)
        self.assertEqual(walkin["user"]["segment"], "yellow")
        self.assertEqual(walkin["user"]["parent_id"], pub["id"])

        code, text = self.fetch_sub(walkin["links"]["subscription"])
        self.assertEqual(code, 200)
        links = base64.b64decode(text).decode().split("\n")
        self.assertEqual(len(links), 3)
        for link in links:
            parts = urlparse(link)
            # Every protocol leg: the yellow edge's HOST (the zone
            # still decides the host), at the walk-in's own doors.
            self.assertEqual(parts.hostname, self.YELLOW_HOST)
            self.assertEqual(
                parts.port, door_port(walkin["user"], parts.scheme)
            )
            self.assertNotEqual(parts.hostname, EDGE_HOST)

    def test_yellow_singbox_and_clash_formats_use_yellow_edge(self):
        self.ensure_public_root()
        walkin = self.walkin(920002)
        token = walkin["links"]["subscription"]

        code, text = self.fetch_sub(token, "singbox")
        self.assertEqual(code, 200)
        client = json.loads(text)
        for outbound in client["outbounds"]:
            if "server" in outbound:
                self.assertEqual(outbound["server"], self.YELLOW_HOST)

        code, text = self.fetch_sub(token, "clash")
        self.assertEqual(code, 200)
        self.assertIn(self.YELLOW_HOST, text)
        self.assertNotIn(EDGE_HOST, text)

    def test_invite_child_stays_green_on_default_edge(self):
        code, root = self.call(
            "POST", "/admin/roots", {"display_name": "Root 65Y"}
        )
        self.assertEqual(code, 201, root)
        code, child = self.call(
            "POST",
            "/telegram/register",
            {
                "invite_token": root["links"]["invite"],
                "telegram_id": 920003,
                "display_name": "Green Child",
            },
        )
        self.assertEqual(code, 201, child)
        self.assertEqual(child["user"]["segment"], "green")

        code, text = self.fetch_sub(child["links"]["subscription"])
        self.assertEqual(code, 200)
        for link in base64.b64decode(text).decode().split("\n"):
            parts = urlparse(link)
            self.assertEqual(parts.hostname, EDGE_HOST)
            self.assertEqual(
                parts.port, door_port(child["user"], parts.scheme))

    def test_bound_accounts_cannot_walk_in(self):
        pub = self.ensure_public_root()
        # An invite-bound (green) account knocking on the public door:
        code, root = self.call(
            "POST", "/admin/roots", {"display_name": "Root 65Y2"}
        )
        self.assertEqual(code, 201, root)
        code, child = self.call(
            "POST",
            "/telegram/register",
            {
                "invite_token": root["links"]["invite"],
                "telegram_id": 920004,
                "display_name": "Green First",
            },
        )
        self.assertEqual(code, 201, child)
        code, obj = self.call(
            "POST",
            "/telegram/register-walkin",
            {"telegram_id": 920004, "display_name": "Second Try"},
        )
        self.assertEqual(code, 409, obj)
        self.assertEqual(obj["user_id"], child["user"]["id"])
        # And a yellow account cannot re-register as green either:
        # one Telegram account, one user, one zone.
        walkin = self.walkin(920005)
        code, obj = self.call(
            "POST",
            "/telegram/register",
            {
                "invite_token": root["links"]["invite"],
                "telegram_id": 920005,
                "display_name": "Zone Hopper",
            },
        )
        self.assertEqual(code, 409, obj)
        self.assertEqual(obj["user_id"], walkin["user"]["id"])
        self.assertEqual(pub["id"], walkin["user"]["parent_id"])


class Stage66MigrationTest(unittest.TestCase):
    """Stage 6.6 migration, in-process: a database written before
    user codes existed gains the column, every legacy user is
    backfilled exactly once with a unique code, and the codes are
    stable across restarts (never re-rolled)."""

    # The users table as the earliest stages wrote it: no telegram_id,
    # no segment, no user_code. Core's CREATE TABLE IF NOT EXISTS
    # leaves it standing; _migrate must bring it up to date.
    LEGACY_USERS = """
    CREATE TABLE users (
        id INTEGER PRIMARY KEY,
        parent_id INTEGER REFERENCES users(id),
        display_name TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        created_at REAL NOT NULL
    );
    """

    def _legacy_db(self):
        tmp = tempfile.TemporaryDirectory()
        path = os.path.join(tmp.name, "legacy.db")
        db = sqlite3.connect(path)
        db.executescript(self.LEGACY_USERS)
        db.execute(
            "INSERT INTO users (id, parent_id, display_name, status,"
            " created_at) VALUES (1, NULL, 'Legacy One', 'active', 1.0)"
        )
        db.execute(
            "INSERT INTO users (id, parent_id, display_name, status,"
            " created_at) VALUES (2, 1, 'Legacy Two', 'active', 2.0)"
        )
        db.commit()
        db.close()
        return tmp, path

    def test_backfill_assigns_unique_codes_once(self):
        sys.path.insert(0, os.path.join(REPO_ROOT, "core"))
        import j4m_core

        tmp, path = self._legacy_db()
        try:
            core = j4m_core.Core(path)
            one = core._user_dict(1)
            two = core._user_dict(2)
            self.assertIsNotNone(
                USER_CODE_RE.match(one["user_code"]), one["user_code"]
            )
            self.assertIsNotNone(
                USER_CODE_RE.match(two["user_code"]), two["user_code"]
            )
            self.assertNotEqual(one["user_code"], two["user_code"])
            # A restart must not re-roll them.
            core2 = j4m_core.Core(path)
            self.assertEqual(
                core2._user_dict(1)["user_code"], one["user_code"]
            )
            self.assertEqual(
                core2._user_dict(2)["user_code"], two["user_code"]
            )
            # Users minted after the migration get fresh codes too.
            code, obj = core2.create_root("Fresh Root")
            self.assertEqual(code, 201, obj)
            self.assertIsNotNone(
                USER_CODE_RE.match(obj["user"]["user_code"])
            )
            self.assertNotIn(
                obj["user"]["user_code"],
                {one["user_code"], two["user_code"]},
            )
        finally:
            tmp.cleanup()


PANEL_TOKEN = "throwaway-panel-token"  # the panel's own credential, stage 7


class Stage7AdminTest(unittest.TestCase):
    """Stage 7: the admin API behind the panel — stats, the cost
    ledger with its EUR 50 alarm, and the revoke switches. Boots its
    own core with a panel token so the panel credential is exercised
    exactly the way production will use it."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp.name, "test-core.db")
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = dict(
            os.environ,
            J4M_CORE_TOKEN=TEST_TOKEN,
            J4M_CORE_BOT_TOKEN=BOT_TOKEN,
            J4M_CORE_PANEL_TOKEN=PANEL_TOKEN,
            J4M_CORE_DB=cls.db_path,
            J4M_CORE_PORT=str(cls.port),
            J4M_EDGE_HOST=EDGE_HOST,
            J4M_EDGE_VLESS_PORT=str(EDGE_PORTS["vless"]),
            J4M_EDGE_HYSTERIA2_PORT=str(EDGE_PORTS["hysteria2"]),
            J4M_EDGE_TUIC_PORT=str(EDGE_PORTS["tuic"]),
            J4M_NODE_VLESS_PORT=str(NODE_PORTS["vless"]),
            J4M_NODE_HYSTERIA2_PORT=str(NODE_PORTS["hysteria2"]),
            J4M_NODE_TUIC_PORT=str(NODE_PORTS["tuic"]),
            J4M_REALITY_PUBLIC_KEY=REALITY_PBK,
            J4M_REALITY_SHORT_ID=REALITY_SID,
            J4M_REALITY_SERVER_NAME=REALITY_SNI,
        )
        cls.proc = subprocess.Popen(
            [sys.executable, CORE_PY],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                req = urllib.request.Request(cls.base + "/health")
                with urllib.request.urlopen(req, timeout=5):
                    return
            except OSError:
                if cls.proc.poll() is not None:
                    out = cls.proc.stdout.read().decode()
                    raise RuntimeError(f"core exited early:\n{out}")
                time.sleep(0.1)
        raise RuntimeError("core did not come up in time")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def call_as(self, token, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def panel(self, method, path, body=None):
        return self.call_as(PANEL_TOKEN, method, path, body)

    def fetch_sub(self, token):
        req = urllib.request.Request(self.base + f"/sub/{token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def test_stats_requires_auth(self):
        code, _ = self.call_as(None, "GET", "/admin/stats")
        self.assertEqual(code, 401)
        code, _ = self.call_as("wrong-token", "GET", "/admin/stats")
        self.assertEqual(code, 401)

    def test_stats_shape_and_counts(self):
        # Delta-based: the class shares one database across methods,
        # so this test measures what its own root changes.
        code, before = self.panel("GET", "/admin/stats")
        self.assertEqual(code, 200, before)
        code, root = self.panel("POST", "/admin/roots",
                                {"display_name": "Stats Root"})
        self.assertEqual(code, 201, root)
        code, stats = self.panel("GET", "/admin/stats")
        self.assertEqual(code, 200, stats)
        self.assertEqual(stats["users"]["total"],
                         before["users"]["total"] + 1)
        self.assertEqual(stats["users"]["active"],
                         before["users"]["active"] + 1)
        self.assertEqual(
            stats["users"]["by_segment"].get("green", 0),
            before["users"]["by_segment"].get("green", 0) + 1)
        signups = sum(g["signups"] for g in stats["users"]["growth_14d"])
        signups_before = sum(
            g["signups"] for g in before["users"]["growth_14d"])
        self.assertEqual(signups, signups_before + 1)
        self.assertIn("monthly_recurring_eur", stats["costs"])
        self.assertIn("alarm", stats["costs"])
        self.assertEqual(stats["events"]["errors_last_24h"], 0)
        self.assertGreaterEqual(stats["events"]["last_24h"], 1)

    def test_cost_ledger_and_alarm(self):
        code, obj = self.panel("POST", "/admin/costs", {
            "label": "core box", "amount_eur": 6.0,
            "period": "monthly", "renewal_date": "2027-01-28"})
        self.assertEqual(code, 201, obj)
        self.assertEqual(obj["summary"]["monthly_recurring_eur"], 6.0)
        self.assertFalse(obj["summary"]["alarm"])
        # Crossing the EUR 50 line must trip the alarm.
        code, obj = self.panel("POST", "/admin/costs", {
            "label": "edge fleet", "amount_eur": 45.0,
            "period": "monthly"})
        self.assertEqual(code, 201, obj)
        self.assertEqual(obj["summary"]["monthly_recurring_eur"], 51.0)
        self.assertTrue(obj["summary"]["alarm"])
        # A one-off is real spend but not burn rate.
        code, obj = self.panel("POST", "/admin/costs", {
            "label": "setup fee", "amount_eur": 100.0,
            "period": "one-off"})
        self.assertEqual(code, 201, obj)
        self.assertEqual(obj["summary"]["monthly_recurring_eur"], 51.0)
        self.assertEqual(obj["summary"]["one_off_total_eur"], 100.0)
        code, obj = self.panel("GET", "/admin/costs")
        self.assertEqual(code, 200, obj)
        self.assertEqual(len(obj["costs"]), 3)

    def test_cost_validation(self):
        for body in (
            {"amount_eur": 5.0},                              # no label
            {"label": "x", "amount_eur": -1},                 # negative
            {"label": "x", "amount_eur": 5.0,
             "period": "weekly"},                             # bad period
            {"label": "x", "amount_eur": 5.0,
             "node_id": 9999},                                # no such node
        ):
            code, obj = self.panel("POST", "/admin/costs", body)
            self.assertIn(code, (400, 404), (body, obj))

    def test_revoke_user_kills_both_links(self):
        code, root = self.panel("POST", "/admin/roots",
                                {"display_name": "Doomed Root"})
        self.assertEqual(code, 201, root)
        user_id = root["user"]["id"]
        sub_token = root["links"]["subscription"]
        invite_token = root["links"]["invite"]
        code, _ = self.fetch_sub(sub_token)
        self.assertEqual(code, 200)
        code, obj = self.panel("POST", f"/admin/users/{user_id}/revoke")
        self.assertEqual(code, 200, obj)
        self.assertEqual(obj["user"]["status"], "revoked")
        # The subscription link is dead and the invite no longer
        # registers anyone.
        code, _ = self.fetch_sub(sub_token)
        self.assertEqual(code, 404)
        code, obj = self.call_as(
            BOT_TOKEN, "POST", "/telegram/register",
            {"invite_token": invite_token, "telegram_id": 424242,
             "display_name": "Latecomer"})
        self.assertNotEqual(code, 201, obj)
        # Revoking a ghost is a 404, not a crash.
        code, _ = self.panel("POST", "/admin/users/9999/revoke")
        self.assertEqual(code, 404)

    def test_user_list_for_panel(self):
        code, root = self.panel("POST", "/admin/roots",
                                {"display_name": "Listed Root"})
        self.assertEqual(code, 201, root)
        code, obj = self.panel("GET", "/admin/users")
        self.assertEqual(code, 200, obj)
        mine = [u for u in obj["users"]
                if u["id"] == root["user"]["id"]]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["display_name"], "Listed Root")
        self.assertEqual(mine[0]["segment"], "green")
        # The list must never carry live link tokens or credentials.
        self.assertNotIn("subscription", mine[0])
        self.assertNotIn("vless_uuid", mine[0])

    def test_updates_endpoint_shape_before_any_check(self):
        code, obj = self.panel("GET", "/admin/updates")
        self.assertEqual(code, 200, obj)
        self.assertEqual(set(obj["engines"]), {"singbox", "xray"})
        for info in obj["engines"].values():
            self.assertIsNone(info["latest"])
            self.assertFalse(info["update_available"])

    def test_revoke_edge(self):
        code, node = self.panel("POST", "/admin/nodes",
                                {"name": "node-x"})
        self.assertEqual(code, 201, node)
        code, edge = self.panel("POST", "/admin/edges", {
            "node_id": node["node"]["id"],
            "address": "203.0.113.10"})
        self.assertEqual(code, 201, edge)
        edge_id = edge["edge"]["id"]
        code, obj = self.panel("POST", f"/admin/edges/{edge_id}/revoke")
        self.assertEqual(code, 200, obj)
        self.assertEqual(obj["edge"]["status"], "revoked")
        code, _ = self.panel("POST", "/admin/edges/9999/revoke")
        self.assertEqual(code, 404)


class ConcurrentCountingTest(unittest.TestCase):
    """Concurrency counting, door model: each user owns edge ports
    (doors); the edge reports (door, real source IP) and the core
    attributes IPs to the door's owner. Boots its own core with the
    ceiling at 2 IPs and zero grace so enforcement is observable
    immediately."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp.name, "test-core.db")
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = dict(
            os.environ,
            J4M_CORE_TOKEN=TEST_TOKEN,
            J4M_CORE_DB=cls.db_path,
            J4M_CORE_PORT=str(cls.port),
            J4M_EDGE_HOST=EDGE_HOST,
            J4M_EDGE_VLESS_PORT=str(EDGE_PORTS["vless"]),
            J4M_EDGE_HYSTERIA2_PORT=str(EDGE_PORTS["hysteria2"]),
            J4M_EDGE_TUIC_PORT=str(EDGE_PORTS["tuic"]),
            J4M_NODE_VLESS_PORT=str(NODE_PORTS["vless"]),
            J4M_NODE_HYSTERIA2_PORT=str(NODE_PORTS["hysteria2"]),
            J4M_NODE_TUIC_PORT=str(NODE_PORTS["tuic"]),
            J4M_REALITY_PUBLIC_KEY=REALITY_PBK,
            J4M_REALITY_SHORT_ID=REALITY_SID,
            J4M_REALITY_SERVER_NAME=REALITY_SNI,
            J4M_MAX_DISTINCT_IPS="2",
            J4M_BREACH_GRACE_SECONDS="0",
        )
        cls.proc = subprocess.Popen(
            [sys.executable, CORE_PY],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                req = urllib.request.Request(cls.base + "/health")
                with urllib.request.urlopen(req, timeout=5):
                    return
            except OSError:
                if cls.proc.poll() is not None:
                    out = cls.proc.stdout.read().decode()
                    raise RuntimeError(f"core exited early:\n{out}")
                time.sleep(0.1)
        raise RuntimeError("core did not come up in time")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method)
        req.add_header("Authorization", f"Bearer {TEST_TOKEN}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def fetch_sub(self, token):
        req = urllib.request.Request(self.base + f"/sub/{token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def report(self, door, ips):
        """Real clients: a connection event per IP plus the
        two-way traffic a genuine session moves — the ceiling
        counts only IPs whose bytes clear the real-traffic floor,
        so a counting report must carry both halves."""
        t = time.time()
        code, obj = self.call("POST", "/edges/stats", {
            "edge": "edge-1",
            "connections": [
                {"door": door, "ip": ip, "ts": t} for ip in ips],
            "usage": [
                {"door": door, "ip": ip, "up": 4096, "down": 4096,
                 "ts": t} for ip in ips],
        })
        self.assertEqual(code, 200, obj)

    def report_bare(self, door, ips):
        """Scanner pattern: connection events and nothing else —
        a bare connect moves no bytes."""
        t = time.time()
        code, obj = self.call("POST", "/edges/stats", {
            "edge": "edge-1",
            "connections": [
                {"door": door, "ip": ip, "ts": t} for ip in ips],
        })
        self.assertEqual(code, 200, obj)

    def report_usage(self, door, rows):
        """Custom byte shapes: [{ip, up, down}] (ip may be None
        for an older edge's unattributed rows)."""
        t = time.time()
        usage = []
        for r in rows:
            row = {"door": door, "up": r["up"], "down": r["down"],
                   "ts": t}
            if r.get("ip") is not None:
                row["ip"] = r["ip"]
            usage.append(row)
        code, obj = self.call("POST", "/edges/stats", {
            "edge": "edge-1",
            "connections": [
                {"door": door, "ip": r["ip"], "ts": t}
                for r in rows if r.get("ip") is not None],
            "usage": usage,
        })
        self.assertEqual(code, 200, obj)

    def breaches_for(self, user_id):
        code, obj = self.call("GET", "/events")
        self.assertEqual(code, 200, obj)
        return [
            e for e in obj["events"]
            if e["kind"] == "concurrent_breach"
            and e["payload"].get("user_id") == user_id]

    def test_user_gets_doors_and_config_points_at_them(self):
        code, root = self.call("POST", "/admin/roots",
                               {"display_name": "Doored"})
        self.assertEqual(code, 201, root)
        user = root["user"]
        # One door in each band: the bands sit DOOR_BLOCKS (300 by
        # default) apart, and a user's index is the same in all
        # three.
        self.assertEqual(user["door_hy2"] - user["door_tcp"], 300)
        self.assertEqual(user["door_tuic"] - user["door_tcp"], 600)
        code, bundle64 = self.fetch_sub(root["links"]["subscription"])
        self.assertEqual(code, 200)
        import base64
        bundle = base64.b64decode(bundle64).decode()
        # Each protocol leg points at the edge host on its own door.
        for link in bundle.splitlines():
            parts = urlparse(link)
            self.assertEqual(parts.hostname, EDGE_HOST)
            self.assertEqual(parts.port, door_port(user, parts.scheme))

    def test_distinct_ips_counted_per_door_owner(self):
        code, root = self.call("POST", "/admin/roots",
                               {"display_name": "Counted"})
        self.assertEqual(code, 201, root)
        ucode = root["user"]["user_code"]
        door = root["user"]["door_tcp"]
        self.report(door, ["198.51.100.1", "198.51.100.2"])
        code, live = self.call("GET", "/admin/live")
        self.assertEqual(live["users"][ucode]["distinct_ips"], 2)
        self.assertFalse(live["users"][ucode]["over_ceiling"])
        # The same household again is still one IP, and a second
        # door of the same user adds its IPs to the same owner.
        self.report(door, ["198.51.100.1"])
        self.report(root["user"]["door_hy2"], ["198.51.100.2"])
        code, live = self.call("GET", "/admin/live")
        self.assertEqual(live["users"][ucode]["distinct_ips"], 2)
        # An unknown door attributes to nobody.
        self.report(29999, ["203.0.113.99"])
        code, live = self.call("GET", "/admin/live")
        self.assertNotIn("203.0.113.99",
                         str(live["users"].values()))

    def test_breach_rotates_credentials_and_keeps_account(self):
        code, root = self.call("POST", "/admin/roots",
                               {"display_name": "Shared Config"})
        self.assertEqual(code, 201, root)
        user_id = root["user"]["id"]
        door = root["user"]["door_tcp"]
        sub_token = root["links"]["subscription"]
        code, bundle_before = self.fetch_sub(sub_token)
        self.assertEqual(code, 200)
        ips = ["203.0.113.1", "203.0.113.2", "203.0.113.3"]
        # Strike one: three households at once, ceiling is two.
        self.report(door, ips)
        code, bundle_after = self.fetch_sub(sub_token)
        self.assertEqual(code, 200)
        # The link lives, but the config behind it is a new one —
        # every pasted copy of the old config just died.
        self.assertNotEqual(bundle_before, bundle_after)
        code, obj = self.call("GET", f"/users/{user_id}")
        self.assertEqual(obj["user"]["status"], "active")
        # The same reports again, inside the same window, are the
        # same episode — not a second strike. (Escalation across
        # episodes is proven in ConcurrentEpisodeTest.)
        self.report(door, ips)
        code, obj = self.call("GET", "/events")
        strikes = sum(
            1 for e in obj["events"]
            if e["kind"] == "concurrent_breach"
            and e["payload"].get("user_id") == user_id)
        self.assertEqual(strikes, 1)

    def test_scanner_noise_never_counts(self):
        """The 29 Dec 2026 finding: bare connects from many IPs —
        port scans and banner grabs on a door — move no traffic,
        so they must never enter the count, however often they
        repeat. Before the real-traffic floor, exactly this
        pattern fired a breach and rotated the credentials of the
        linkless public root, whose doors no real client could
        have been using at all."""
        code, root = self.call("POST", "/admin/roots",
                               {"display_name": "Scanned"})
        self.assertEqual(code, 201, root)
        user_id = root["user"]["id"]
        ucode = root["user"]["user_code"]
        door = root["user"]["door_tcp"]
        code, bundle_before = self.fetch_sub(
            root["links"]["subscription"])
        self.assertEqual(code, 200)
        noise = [f"192.0.2.{n}" for n in range(1, 8)]
        for _ in range(3):
            self.report_bare(door, noise)
        code, live = self.call("GET", "/admin/live")
        self.assertEqual(
            live["users"].get(ucode, {}).get("distinct_ips", 0), 0)
        # No breach, no rotation (the bundle is byte-identical),
        # no strike, account untouched.
        self.assertEqual(self.breaches_for(user_id), [])
        code, bundle_after = self.fetch_sub(
            root["links"]["subscription"])
        self.assertEqual(code, 200)
        self.assertEqual(bundle_before, bundle_after)
        code, obj = self.call("GET", f"/users/{user_id}")
        self.assertEqual(obj["user"]["status"], "active")

    def test_up_only_and_below_floor_traffic_do_not_count(self):
        """Bytes alone are not enough either. A probe that only
        shouts up the port — the node never answers, down stays
        zero — and a two-way trickle under the floor both stay
        uncounted; only real two-way traffic above the floor
        enters the count."""
        code, root = self.call("POST", "/admin/roots",
                               {"display_name": "Probed"})
        self.assertEqual(code, 201, root)
        ucode = root["user"]["user_code"]
        door = root["user"]["door_tcp"]
        self.report_usage(door, [
            {"ip": "198.51.100.10", "up": 60000, "down": 0},
            {"ip": "198.51.100.11", "up": 300, "down": 300},
            {"ip": "198.51.100.12", "up": 2000, "down": 2000},
        ])
        code, live = self.call("GET", "/admin/live")
        self.assertEqual(live["users"][ucode]["distinct_ips"], 1)
        self.assertEqual(live["users"][ucode]["ips"],
                         ["198.51.100.12"])
        self.assertFalse(live["users"][ucode]["over_ceiling"])

    def test_noise_does_not_pad_a_real_count(self):
        """The ceiling in this class is two: two real households
        plus a crowd of bare scanner connects is a count of two,
        not a breach."""
        code, root = self.call("POST", "/admin/roots",
                               {"display_name": "Mostly Real"})
        self.assertEqual(code, 201, root)
        user_id = root["user"]["id"]
        ucode = root["user"]["user_code"]
        door = root["user"]["door_tcp"]
        self.report(door, ["203.0.113.1", "203.0.113.2"])
        self.report_bare(
            door, [f"192.0.2.{n}" for n in range(1, 6)])
        code, live = self.call("GET", "/admin/live")
        self.assertEqual(live["users"][ucode]["distinct_ips"], 2)
        self.assertFalse(live["users"][ucode]["over_ceiling"])
        self.assertEqual(self.breaches_for(user_id), [])

    def test_unattributed_bytes_qualify_nobody(self):
        """An older edge reports byte deltas per door with no
        source IP: they can be attributed to no source, so they
        count for nobody — not toward the ceiling, and (since
        the meter fix) not as usage either — the safe side of a
        mixed fleet during a rollout."""
        code, root = self.call("POST", "/admin/roots",
                               {"display_name": "Old Edge"})
        self.assertEqual(code, 201, root)
        user_id = root["user"]["id"]
        ucode = root["user"]["user_code"]
        door = root["user"]["door_tcp"]
        self.report_bare(
            door, ["203.0.113.1", "203.0.113.2", "203.0.113.3"])
        self.report_usage(door, [
            {"ip": None, "up": 90000, "down": 90000},
        ])
        code, live = self.call("GET", "/admin/live")
        self.assertEqual(
            live["users"].get(ucode, {}).get("distinct_ips", 0), 0)
        self.assertEqual(self.breaches_for(user_id), [])


class ConcurrentEpisodeTest(unittest.TestCase):
    """One breach per episode: reports repeat every minute in
    production, and the same over-ceiling window must not fire
    strike after strike. A new strike needs the count to fall back
    under the ceiling first (a genuinely new episode). Boots its
    own core with a 3-second window so episodes can end."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = dict(
            os.environ,
            J4M_CORE_TOKEN=TEST_TOKEN,
            J4M_CORE_DB=os.path.join(cls.tmp.name, "ep.db"),
            J4M_CORE_PORT=str(cls.port),
            J4M_EDGE_HOST=EDGE_HOST,
            J4M_EDGE_VLESS_PORT=str(EDGE_PORTS["vless"]),
            J4M_EDGE_HYSTERIA2_PORT=str(EDGE_PORTS["hysteria2"]),
            J4M_EDGE_TUIC_PORT=str(EDGE_PORTS["tuic"]),
            J4M_NODE_VLESS_PORT=str(NODE_PORTS["vless"]),
            J4M_NODE_HYSTERIA2_PORT=str(NODE_PORTS["hysteria2"]),
            J4M_NODE_TUIC_PORT=str(NODE_PORTS["tuic"]),
            J4M_REALITY_PUBLIC_KEY=REALITY_PBK,
            J4M_REALITY_SHORT_ID=REALITY_SID,
            J4M_REALITY_SERVER_NAME=REALITY_SNI,
            J4M_MAX_DISTINCT_IPS="2",
            J4M_BREACH_GRACE_SECONDS="0",
            J4M_STATS_WINDOW_SECONDS="3",
        )
        cls.proc = subprocess.Popen(
            [sys.executable, CORE_PY], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                req = urllib.request.Request(cls.base + "/health")
                with urllib.request.urlopen(req, timeout=5):
                    return
            except OSError:
                if cls.proc.poll() is not None:
                    out = cls.proc.stdout.read().decode()
                    raise RuntimeError(f"core exited early:\n{out}")
                time.sleep(0.1)
        raise RuntimeError("core did not come up in time")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method)
        req.add_header("Authorization", f"Bearer {TEST_TOKEN}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def breaches(self, user_id):
        code, ev = self.call("GET", "/events")
        self.assertEqual(code, 200, ev)
        return sum(
            1 for e in ev["events"]
            if e["kind"] == "concurrent_breach"
            and e["payload"].get("user_id") == user_id)

    def test_repeated_reports_fire_once_per_episode(self):
        code, root = self.call("POST", "/admin/roots",
                               {"display_name": "Episodic"})
        self.assertEqual(code, 201, root)
        user_id = root["user"]["id"]
        door = root["user"]["door_tcp"]
        ips = ["203.0.113.1", "203.0.113.2", "203.0.113.3"]

        def report():
            # Real sharing: connection events plus the two-way
            # traffic that clears the real-traffic floor — the
            # ceiling counts traffic, not bare connections.
            t = time.time()
            code, obj = self.call("POST", "/edges/stats", {
                "edge": "edge-1",
                "connections": [
                    {"door": door, "ip": ip, "ts": t} for ip in ips],
                "usage": [
                    {"door": door, "ip": ip, "up": 4096,
                     "down": 4096, "ts": t} for ip in ips]})
            self.assertEqual(code, 200, obj)

        report()
        report()
        report()
        self.assertEqual(self.breaches(user_id), 1)
        # Let the window lapse and cross again: a second, distinct
        # episode — and a second strike.
        time.sleep(4)
        report()
        self.assertEqual(self.breaches(user_id), 2)
        # Third episode: rotation was offered twice and the sharing
        # went on — the account itself is revoked.
        time.sleep(4)
        report()
        self.assertEqual(self.breaches(user_id), 3)
        code, obj = self.call("GET", f"/users/{user_id}")
        self.assertEqual(obj["user"]["status"], "revoked")
        req = urllib.request.Request(
            self.base + f"/sub/{root['links']['subscription']}")
        try:
            with urllib.request.urlopen(req, timeout=5):
                self.fail("a revoked user's subscription must 404")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 404)


class Stage7WatchmanTest(unittest.TestCase):
    """The update watchman, unit-level: the Core gets a fake release
    fetcher, so no test ever touches the real GitHub. A node that
    heartbeats an old engine version must light up as
    update-available; a failed fetch must read as a failed check,
    not as 'no update'."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, REPO_ROOT)
        sys.path.insert(0, os.path.join(REPO_ROOT, "core"))
        import j4m_core
        cls.j4m_core = j4m_core

    def make_core(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        def fake_fetcher(repo):
            if "sing-box" in repo:
                return {"tag": "9.9.9",
                        "url": "https://example.invalid/rel"}
            raise OSError("network is down (fake)")

        return self.j4m_core.Core(
            os.path.join(tmp.name, "watchman.db"),
            release_fetcher=fake_fetcher)

    def test_check_records_latest_and_failure(self):
        core = self.make_core()
        code, view = core.check_updates()
        self.assertEqual(code, 200)
        self.assertEqual(view["engines"]["singbox"]["latest"], "9.9.9")
        self.assertIsNone(view["engines"]["xray"]["latest"])
        self.assertIn("network is down",
                      view["engines"]["xray"]["error"])

    def test_old_running_version_flags_update(self):
        core = self.make_core()
        core.node_heartbeat("node-1", "singbox", "1.0.0")
        core.check_updates()
        code, view = core.updates_status()
        self.assertEqual(code, 200)
        singbox = view["engines"]["singbox"]
        self.assertTrue(singbox["update_available"])
        self.assertEqual(singbox["running"],
                         [{"node": "node-1", "version": "1.0.0"}])
        # Same version as the latest release: no flag.
        core.node_heartbeat("node-2", "singbox", "9.9.9")
        code, view = core.updates_status()
        versions = {n["node"]: n["version"]
                    for n in view["engines"]["singbox"]["running"]}
        self.assertEqual(versions["node-2"], "9.9.9")


EYE_TOKEN = TEST_TOKEN + "-eye"


class Stage8Test(unittest.TestCase):
    """Stage 8 — detection and rotation. Boots its own core with
    the detection thresholds shrunk to seconds (a heartbeat goes
    stale in 3s, the eye's block span is 0s, eye silence alarms at
    3s) so the state machine can be driven end to end in test time.
    The thresholds are env knobs precisely so this is possible;
    production runs the defaults (minutes, not seconds)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = dict(
            os.environ,
            J4M_CORE_TOKEN = TEST_TOKEN,
            J4M_CORE_EYE_TOKEN = EYE_TOKEN,
            J4M_CORE_DB=os.path.join(cls.tmp.name, "s8.db"),
            J4M_CORE_PORT=str(cls.port),
            J4M_EDGE_HOST=EDGE_HOST,
            J4M_EDGE_VLESS_PORT=str(EDGE_PORTS["vless"]),
            J4M_EDGE_HYSTERIA2_PORT=str(EDGE_PORTS["hysteria2"]),
            J4M_EDGE_TUIC_PORT=str(EDGE_PORTS["tuic"]),
            J4M_NODE_VLESS_PORT=str(NODE_PORTS["vless"]),
            J4M_NODE_HYSTERIA2_PORT=str(NODE_PORTS["hysteria2"]),
            J4M_NODE_TUIC_PORT=str(NODE_PORTS["tuic"]),
            J4M_REALITY_PUBLIC_KEY=REALITY_PBK,
            J4M_REALITY_SHORT_ID=REALITY_SID,
            J4M_REALITY_SERVER_NAME=REALITY_SNI,
            J4M_EDGE_STALE_SECONDS="3",
            J4M_EYE_BLOCK_SPAN_SECONDS="0",
            J4M_EYE_SILENCE_SECONDS="3",
        )
        cls.proc = subprocess.Popen(
            [sys.executable, CORE_PY], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                req = urllib.request.Request(cls.base + "/health")
                with urllib.request.urlopen(req, timeout=5):
                    return
            except OSError:
                if cls.proc.poll() is not None:
                    out = cls.proc.stdout.read().decode()
                    raise RuntimeError(f"core exited early:\n{out}")
                time.sleep(0.1)
        raise RuntimeError("core did not come up in time")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def call(self, method, path, body=None, token = TEST_TOKEN):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method)
        if token is not None:
            req.add_header("Authorization", f"Bearer {token}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, {}

    def heartbeat(self, name, target_ok=True):
        code, obj = self.call("POST", "/edges/heartbeat",
                              {"edge": name, "ts": time.time(),
                               "target_ok": target_ok})
        self.assertEqual(code, 200, obj)
        return obj

    def edge_view(self, name):
        code, obj = self.call("GET", "/admin/edges")
        self.assertEqual(code, 200, obj)
        for e in obj["edges"]:
            if e.get("name") == name:
                return e
        return None

    def events(self, kind=None):
        code, obj = self.call("GET", "/events")
        self.assertEqual(code, 200, obj)
        ev = obj["events"]
        if kind is not None:
            ev = [e for e in ev if e["kind"] == kind]
        return ev

    # -- heartbeat liveness -------------------------------------------

    def test_heartbeat_creates_the_edge_row_and_reads_alive(self):
        obj = self.heartbeat("edge-hb", target_ok=True)
        self.assertEqual(obj["verdict"], "ok")
        view = self.edge_view("edge-hb")
        self.assertIsNotNone(view)
        self.assertTrue(view["alive"])
        self.assertEqual(view["verdict"], "ok")
        self.assertEqual(view["last_target_ok"], 1)
        # A later pulse updates the same row, never a second one.
        self.heartbeat("edge-hb", target_ok=False)
        code, obj = self.call("GET", "/admin/edges")
        named = [e for e in obj["edges"] if e.get("name") == "edge-hb"]
        self.assertEqual(len(named), 1)
        self.assertEqual(named[0]["last_target_ok"], 0)

    def test_heartbeat_requires_a_name_and_a_boolean(self):
        code, _ = self.call("POST", "/edges/heartbeat",
                            {"edge": "edge-hb"})
        self.assertEqual(code, 400)
        code, _ = self.call("POST", "/edges/heartbeat",
                            {"target_ok": True})
        self.assertEqual(code, 400)
        code, _ = self.call("POST", "/edges/heartbeat",
                            {"edge": "edge-hb", "target_ok": True},
                            token = None)
        self.assertEqual(code, 401)

    def test_stale_heartbeat_reads_down_not_blocked(self):
        self.heartbeat("edge-quiet")
        time.sleep(3.5)
        view = self.edge_view("edge-quiet")
        self.assertFalse(view["alive"])
        self.assertEqual(view["verdict"], "down")

    # -- the eye and the verdict machine ------------------------------

    def eye(self, name, reachable, token = EYE_TOKEN):
        return self.call(
            "POST", "/eye/report",
            {"edge": name, "reachable": reachable,
             "latency_ms": 42 if reachable else None,
             "ts": time.time()},
            token = token)

    def eye_as(self, name, reachable, eye_id):
        return self.call(
            "POST", "/eye/report",
            {"edge": name, "reachable": reachable,
             "latency_ms": 42 if reachable else None,
             "ts": time.time(), "eye_id": eye_id},
            token = EYE_TOKEN)

    # -- rotation ------------------------------------------------------

    def root_tokens(self):
        """The class's green root and public (yellow) root tokens,
        created on first use: the rotation tests watch their
        permanent bundles move between hosts."""
        cls = type(self)
        if not hasattr(cls, "green_tok"):
            code, green = self.call(
                "POST", "/admin/roots",
                {"display_name": "S8 Green Root", "zone": "green"})
            assert code == 201, green
            cls.green_tok = green["links"]["subscription"] \
                .rstrip("/").rsplit("/", 1)[-1]
            code, pub = self.call(
                "POST", "/admin/public-root",
                {"display_name": "S8 Public Root"})
            assert code == 201, pub
            cls.public_tok = pub["links"]["subscription"] \
                .rstrip("/").rsplit("/", 1)[-1]
        return cls.green_tok, cls.public_tok

    def bundle_hosts(self, token):
        req = urllib.request.Request(self.base + f"/sub/{token}")
        with urllib.request.urlopen(req, timeout=5) as resp:
            text = resp.read().decode()
        if "://" not in text:
            # The core answers some clients with the base64 form.
            try:
                text = base64.b64decode(text.strip()).decode()
            except ValueError:
                pass
        hosts = set()
        for line in text.splitlines():
            if "://" in line and "@" in line:
                hosts.add(
                    line.split("@", 1)[1].split(":", 1)[0])
        return hosts

    def register_v8(self, name, host, segment, role):
        code, obj = self.call("POST", "/admin/edges", {
            "name": name, "host": host, "vless_port": 443,
            "hysteria2_port": 443, "tuic_port": 8443,
            "segment": segment, "role": role})
        self.assertIn(code, (200, 201), obj)
        return obj["edge"]

    # -- node draining --------------------------------------------------

    def bundle_text(self, token):
        req = urllib.request.Request(self.base + f"/sub/{token}")
        with urllib.request.urlopen(req, timeout=5) as resp:
            text = resp.read().decode()
        if "://" not in text:
            try:
                text = base64.b64decode(text.strip()).decode()
            except ValueError:
                pass
        return text

    def test_draining_excludes_the_node_from_new_renders(self):
        green_tok, _ = self.root_tokens()
        code, obj = self.call("POST", "/admin/nodes",
                              {"name": "s8-node-a"})
        self.assertEqual(code, 201, obj)
        node_a = obj["node"]["id"]
        code, obj = self.call(
            "POST", f"/nodes/{node_a}/engine",
            {"engine": "xray"})
        self.assertEqual(code, 200, obj)
        # Node A is the only node: renders use its xray set (the
        # VLESS leg alone) — one link in the bundle.
        text = self.bundle_text(green_tok)
        self.assertEqual(text.count("://"), 1)
        code, obj = self.call("POST", "/admin/nodes",
                              {"name": "s8-node-b"})
        self.assertEqual(code, 201, obj)
        # Drain A: it is told so on its own config fetch, and it
        # keeps its own engine there — draining is not a shutdown.
        code, obj = self.call(
            "POST", f"/admin/nodes/{node_a}/draining",
            {"draining": True})
        self.assertEqual(code, 200, obj)
        self.assertEqual(obj["node"]["draining"], 1)
        code, obj = self.call(
            "GET", "/nodes/config?node=s8-node-a")
        self.assertEqual(code, 200, obj)
        self.assertTrue(obj["draining"])
        self.assertEqual(obj["engine"], "xray")
        # But NEW renders pass it over: node B's sing-box set
        # (three legs) renders instead.
        text = self.bundle_text(green_tok)
        self.assertEqual(text.count("://"), 3)
        # Undrain, and A wins renders again.
        code, obj = self.call(
            "POST", f"/admin/nodes/{node_a}/draining",
            {"draining": False})
        self.assertEqual(code, 200, obj)
        text = self.bundle_text(green_tok)
        self.assertEqual(text.count("://"), 1)
        # Unknown nodes and non-boolean flags are refused.
        code, _ = self.call("POST", "/admin/nodes/999999/draining",
                            {"draining": True})
        self.assertEqual(code, 404)
        code, _ = self.call(
            "POST", f"/admin/nodes/{node_a}/draining",
            {"draining": "yes"})
        self.assertEqual(code, 400)

    def test_05_seeded_assignment_matches_the_env_edge(self):
        code, obj = self.call("GET", "/admin/edges")
        self.assertEqual(code, 200, obj)
        self.assertEqual(obj["assignments"]["green"], "env-edge")
        self.assertIsNone(obj["assignments"]["yellow"])
        seeded = [e for e in obj["edges"] if e["name"] == "env-edge"]
        self.assertEqual(len(seeded), 1)
        self.assertEqual(seeded[0]["host"], EDGE_HOST)
        self.assertEqual(seeded[0]["role"], "active")
        self.assertEqual(seeded[0]["segment"], "green")

    def test_10_rotation_moves_the_segment_to_the_live_standby(self):
        green_tok, public_tok = self.root_tokens()
        self.heartbeat("env-edge")
        self.register_v8("edge-spare", "spare.example.invalid",
                         "green", "standby")
        self.heartbeat("edge-spare")
        self.assertEqual(self.bundle_hosts(green_tok), {EDGE_HOST})
        for _ in range(3):
            code, obj = self.eye("env-edge", False)
        self.assertEqual(obj["verdict"], "blocked")
        rotated = [e for e in self.events("edge_rotated")
                   if e["payload"].get("segment") == "green"]
        self.assertEqual(len(rotated), 1)
        self.assertEqual(rotated[0]["payload"]["to_edge"],
                         "edge-spare")
        self.assertEqual(self.edge_view("env-edge")["role"],
                         "burned")
        self.assertEqual(self.edge_view("edge-spare")["role"],
                         "active")
        code, obj = self.call("GET", "/admin/edges")
        self.assertEqual(obj["assignments"]["green"], "edge-spare")
        # The permanent link now renders the standby's host...
        self.assertEqual(self.bundle_hosts(green_tok),
                         {"spare.example.invalid"})
        # ...and yellow, which shares the one physical edge until
        # it is given an edge of its own, follows it to safety.
        self.assertEqual(self.bundle_hosts(public_tok),
                         {"spare.example.invalid"})

    def test_20_a_second_rotation_inside_the_cooldown_is_deferred(
            self):
        # Green now lives on edge-spare, rotated there moments ago —
        # inside the one-hour cooldown.
        self.heartbeat("edge-spare")
        self.register_v8("edge-spare-2", "spare2.example.invalid",
                         "green", "standby")
        self.heartbeat("edge-spare-2")
        for _ in range(3):
            code, obj = self.eye("edge-spare", False)
        self.assertEqual(obj["verdict"], "blocked")
        deferred = [e for e in self.events("edge_rotation_deferred")
                    if e["payload"].get("edge") == "edge-spare"]
        self.assertEqual(len(deferred), 1)
        self.assertEqual(self.edge_view("edge-spare")["role"],
                         "active")
        code, obj = self.call("GET", "/admin/edges")
        self.assertEqual(obj["assignments"]["green"], "edge-spare")

    def test_30_blocked_without_a_standby_is_urgent(self):
        _, public_tok = self.root_tokens()
        self.register_v8("edge-yellow-1", "yellow1.example.invalid",
                         "yellow", "active")
        self.heartbeat("edge-yellow-1")
        self.assertEqual(self.bundle_hosts(public_tok),
                         {"yellow1.example.invalid"})
        for _ in range(3):
            code, obj = self.eye("edge-yellow-1", False)
        self.assertEqual(obj["verdict"], "blocked")
        urgent = [e for e in self.events("edge_rotation_urgent")
                  if e["payload"].get("edge") == "edge-yellow-1"]
        self.assertEqual(len(urgent), 1)
        # Nothing moved: no standby, no rotation, same bundle.
        self.assertEqual(self.edge_view("edge-yellow-1")["role"],
                         "active")
        self.assertEqual(self.bundle_hosts(public_tok),
                         {"yellow1.example.invalid"})

    def test_40_setting_a_role_by_hand_moves_the_assignment(self):
        _, public_tok = self.root_tokens()
        spare = self.register_v8(
            "edge-yellow-2", "yellow2.example.invalid",
            "yellow", "standby")
        code, obj = self.call(
            "POST", f"/admin/edges/{spare['id']}/role",
            {"role": "active"})
        self.assertEqual(code, 200, obj)
        self.assertEqual(self.edge_view("edge-yellow-2")["role"],
                         "active")
        self.assertEqual(self.edge_view("edge-yellow-1")["role"],
                         "standby")
        self.assertEqual(self.bundle_hosts(public_tok),
                         {"yellow2.example.invalid"})
        # An edge with no segment cannot be made active.
        orphan = self.register_v8(
            "edge-orphan", "orphan.example.invalid", None, None)
        code, obj = self.call(
            "POST", f"/admin/edges/{orphan['id']}/role",
            {"role": "active"})
        self.assertEqual(code, 400, obj)

    def test_eye_route_answers_only_to_the_eye_token(self):
        self.heartbeat("edge-eye-auth")
        # The core's own token does not open the eye's route...
        code, _ = self.eye("edge-eye-auth", True, token = TEST_TOKEN)
        self.assertEqual(code, 401)
        # ...no token does not...
        code, _ = self.eye("edge-eye-auth", True, token = None)
        self.assertEqual(code, 401)
        # ...the eye token does...
        code, obj = self.eye("edge-eye-auth", True)
        self.assertEqual(code, 200, obj)
        # ...and the eye token opens nothing else.
        code, _ = self.call("GET", "/admin/edges", token = EYE_TOKEN)
        self.assertEqual(code, 401)
        code, _ = self.call("POST", "/edges/heartbeat",
                            {"edge": "edge-eye-auth",
                             "target_ok": True},
                            token = EYE_TOKEN)
        self.assertEqual(code, 401)

    def test_eye_report_about_an_unknown_edge_is_refused(self):
        code, obj = self.eye("edge-never-heard-of", False)
        self.assertEqual(code, 404, obj)

    def test_eye_witnesses_are_stored_per_eye(self):
        # The real-phone fix: two phones witnessing the same edge
        # keep separate rows — neither overwrites the other — while
        # the edge-row aggregate keeps its old meaning (the latest
        # report speaks), so verdicts are untouched.
        self.heartbeat("edge-two-eyes")
        code, _ = self.eye_as("edge-two-eyes", True, "eye-athens")
        self.assertEqual(code, 200)
        code, _ = self.eye_as("edge-two-eyes", False, "eye-iran")
        self.assertEqual(code, 200)
        view = self.edge_view("edge-two-eyes")
        by_id = {w["eye_id"]: w for w in view["eyes"]}
        self.assertEqual(set(by_id), {"eye-athens", "eye-iran"})
        self.assertTrue(by_id["eye-athens"]["reachable"])
        self.assertFalse(by_id["eye-iran"]["reachable"])
        self.assertEqual(by_id["eye-athens"]["latency_ms"], 42.0)
        # The aggregate still reflects the LAST report (iran's
        # failure), exactly as the single-witness core behaved.
        self.assertEqual(view["eye_reachable"], 0)
        # A fresh report from athens updates only athens' row.
        code, _ = self.eye_as("edge-two-eyes", True, "eye-athens")
        self.assertEqual(code, 200)
        view = self.edge_view("edge-two-eyes")
        by_id = {w["eye_id"]: w for w in view["eyes"]}
        self.assertEqual(len(by_id), 2)
        self.assertTrue(by_id["eye-athens"]["reachable"])
        self.assertFalse(by_id["eye-iran"]["reachable"])
        self.assertEqual(view["eye_reachable"], 1)

    def test_eye_report_without_eye_id_keeps_no_witness_row(self):
        # The v1.0 app sends no eye_id: its reports still count
        # toward the aggregate, and no per-eye row appears.
        self.heartbeat("edge-anon-eye")
        code, _ = self.eye("edge-anon-eye", True)
        self.assertEqual(code, 200)
        view = self.edge_view("edge-anon-eye")
        self.assertEqual(view["eye_reachable"], 1)
        self.assertEqual(view["eyes"], [])

    def test_eye_report_rejects_a_bad_eye_id(self):
        self.heartbeat("edge-bad-eye-id")
        code, obj = self.call(
            "POST", "/eye/report",
            {"edge": "edge-bad-eye-id", "reachable": True,
             "latency_ms": 42, "ts": time.time(), "eye_id": 123},
            token = EYE_TOKEN)
        self.assertEqual(code, 400, obj)
        code, obj = self.call(
            "POST", "/eye/report",
            {"edge": "edge-bad-eye-id", "reachable": True,
             "latency_ms": 42, "ts": time.time(),
             "eye_id": "x" * 65},
            token = EYE_TOKEN)
        self.assertEqual(code, 400, obj)

    def eye_edges(self, token = EYE_TOKEN):
        return self.call("GET", "/eye/edges", token = token)

    def test_eye_edges_lists_probeable_edges_only(self):
        self.register_v8("eye-list-a", "lista.example.invalid",
                         "green", "standby")
        self.register_v8("eye-list-b", "listb.example.invalid",
                         None, None)
        # A heartbeat alone gives an edge no public face: it is
        # witnessed liveness, not a probe target, until registration
        # gives it a host.
        self.heartbeat("eye-list-ghost")
        code, obj = self.eye_edges()
        self.assertEqual(code, 200, obj)
        by_name = {e["name"]: e for e in obj["edges"]}
        self.assertEqual(by_name["eye-list-a"], {
            "name": "eye-list-a", "host": "lista.example.invalid",
            "tcp_port": 443, "http_port": 80})
        self.assertEqual(by_name["eye-list-b"]["host"],
                         "listb.example.invalid")
        self.assertNotIn("eye-list-ghost", by_name)
        # Burned is gone for good: it drops off the probe list.
        code, obj = self.call("GET", "/admin/edges")
        a_id = [e for e in obj["edges"]
                if e["name"] == "eye-list-a"][0]["id"]
        code, obj = self.call("POST", f"/admin/edges/{a_id}/role",
                              {"role": "burned"})
        self.assertEqual(code, 200, obj)
        code, obj = self.eye_edges()
        by_name = {e["name"]: e for e in obj["edges"]}
        self.assertNotIn("eye-list-a", by_name)
        self.assertIn("eye-list-b", by_name)
        # And a revoked edge leaves the list too.
        code, obj = self.call("GET", "/admin/edges")
        b_id = [e for e in obj["edges"]
                if e["name"] == "eye-list-b"][0]["id"]
        code, obj = self.call("POST", f"/admin/edges/{b_id}/revoke")
        self.assertEqual(code, 200, obj)
        code, obj = self.eye_edges()
        self.assertNotIn("eye-list-b",
                         {e["name"] for e in obj["edges"]})

    def test_eye_edges_answers_only_to_the_eye_token(self):
        # The core's own token does not open the eye's list...
        code, _ = self.eye_edges(token = TEST_TOKEN)
        self.assertEqual(code, 401)
        # ...no token does not...
        code, _ = self.eye_edges(token = None)
        self.assertEqual(code, 401)
        # ...a wrong eye token does not...
        code, _ = self.eye_edges(token = "eye-wrong")
        self.assertEqual(code, 401)
        # ...the eye token does.
        code, obj = self.eye_edges()
        self.assertEqual(code, 200, obj)
        self.assertIn("edges", obj)

    def test_eye_failures_walk_suspect_then_blocked_then_ok(self):
        self.heartbeat("edge-eye")
        code, obj = self.eye("edge-eye", False)
        self.assertEqual(code, 200, obj)
        self.assertEqual(obj["verdict"], "suspect")
        self.eye("edge-eye", False)
        code, obj = self.eye("edge-eye", False)
        self.assertEqual(obj["verdict"], "blocked")
        view = self.edge_view("edge-eye")
        self.assertEqual(view["verdict"], "blocked")
        self.assertEqual(view["eye_fail_streak"], 3)
        # Every transition is in the audit log, in order.
        transitions = [
            (e["payload"]["from"], e["payload"]["to"])
            for e in self.events("edge_verdict")
            if e["payload"].get("edge") == "edge-eye"
        ]
        self.assertEqual(
            transitions,
            [("unknown", "ok"), ("ok", "suspect"),
             ("suspect", "blocked")])
        # The eye reaching it again clears the verdict.
        code, obj = self.eye("edge-eye", True)
        self.assertEqual(obj["verdict"], "ok")
        view = self.edge_view("edge-eye")
        self.assertEqual(view["eye_fail_streak"], 0)
        self.assertEqual(view["eye_reachable"], 1)

    def test_blocked_needs_a_live_pulse(self):
        # The eye convicts only an edge that is demonstrably alive:
        # an edge whose pulse has gone stale reads down, and eye
        # failures against it change nothing.
        self.heartbeat("edge-dead")
        time.sleep(3.5)
        for _ in range(3):
            code, obj = self.eye("edge-dead", False)
            self.assertEqual(code, 200, obj)
        self.assertEqual(obj["verdict"], "down")
        self.assertEqual(self.edge_view("edge-dead")["verdict"], "down")

    def test_eye_silence_raises_an_alarm_and_nothing_more(self):
        self.heartbeat("edge-watched")
        code, _ = self.eye("edge-watched", True)
        self.assertEqual(code, 200)
        time.sleep(3.5)
        # The edge's own pulse is fresh (only the EYE has gone
        # quiet), and a read settles the state machine: the silence
        # crosses its line and the alarm event lands — once.
        self.heartbeat("edge-watched")
        view = self.edge_view("edge-watched")
        self.assertTrue(view["eye_silent"])
        self.assertEqual(view["verdict"], "ok")
        silent = [e for e in self.events("eye_silent")
                  if e["payload"].get("edge") == "edge-watched"]
        self.assertEqual(len(silent), 1)
        self.edge_view("edge-watched")
        silent = [e for e in self.events("eye_silent")
                  if e["payload"].get("edge") == "edge-watched"]
        self.assertEqual(len(silent), 1)
        # And silence alone never touches a verdict or a rotation.
        self.assertEqual(view["verdict"], "ok")
        rotated = [e for e in self.events("edge_rotated")
                   if e["payload"].get("from_edge") == "edge-watched"]
        self.assertEqual(rotated, [])

    def test_admin_edges_carries_node_heartbeats(self):
        code, _ = self.call("POST", "/nodes/heartbeat",
                            {"node": "node-1", "engine": "singbox"})
        self.assertEqual(code, 200)
        code, obj = self.call("GET", "/admin/edges")
        self.assertEqual(code, 200, obj)
        nodes = {n["name"]: n for n in obj["nodes"]}
        self.assertIn("node-1", nodes)
        self.assertIsNotNone(nodes["node-1"]["last_heartbeat"])


class SuspicionFlagMigrationTest(unittest.TestCase):
    """Stage 9 (pulled forward): the flag columns land on an
    old-schema database through the migration guards, and every
    existing row keeps its data and starts unflagged."""

    def test_migration_adds_flag_columns_without_touching_data(self):
        sys.path.insert(0, os.path.join(REPO_ROOT, "core"))
        import j4m_core

        tmp = tempfile.TemporaryDirectory()
        path = os.path.join(tmp.name, "legacy.db")
        try:
            db = sqlite3.connect(path)
            db.executescript(Stage66MigrationTest.LEGACY_USERS)
            db.execute(
                "INSERT INTO users (id, parent_id, display_name,"
                " status, created_at) VALUES"
                " (1, NULL, 'Legacy One', 'active', 1.0)")
            db.commit()
            db.close()
            core = j4m_core.Core(path)
            one = core._user_dict(1)
            self.assertEqual(one["display_name"], "Legacy One")
            self.assertEqual(one["status"], "active")
            self.assertEqual(one["flagged"], 0)
            self.assertIsNone(one["flag_reason"])
            self.assertIsNone(one["flagged_at"])
            # And a restart does not disturb the new columns.
            core2 = j4m_core.Core(path)
            self.assertEqual(core2._user_dict(1)["flagged"], 0)
        finally:
            tmp.cleanup()


class SuspicionFlagTest(unittest.TestCase):
    """Stage 9 (pulled forward): the suspicion flag — set it with a
    reason, see it in the panel's user list with its signal summary,
    clear it, and prove the flag never touched the user's access.
    Boots its own core with a panel token, like Stage7AdminTest."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp.name, "test-core.db")
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = dict(
            os.environ,
            J4M_CORE_TOKEN=TEST_TOKEN,
            J4M_CORE_BOT_TOKEN=BOT_TOKEN,
            J4M_CORE_PANEL_TOKEN=PANEL_TOKEN,
            J4M_CORE_DB=cls.db_path,
            J4M_CORE_PORT=str(cls.port),
            J4M_EDGE_HOST=EDGE_HOST,
            J4M_EDGE_VLESS_PORT=str(EDGE_PORTS["vless"]),
            J4M_EDGE_HYSTERIA2_PORT=str(EDGE_PORTS["hysteria2"]),
            J4M_EDGE_TUIC_PORT=str(EDGE_PORTS["tuic"]),
            J4M_NODE_VLESS_PORT=str(NODE_PORTS["vless"]),
            J4M_NODE_HYSTERIA2_PORT=str(NODE_PORTS["hysteria2"]),
            J4M_NODE_TUIC_PORT=str(NODE_PORTS["tuic"]),
            J4M_REALITY_PUBLIC_KEY=REALITY_PBK,
            J4M_REALITY_SHORT_ID=REALITY_SID,
            J4M_REALITY_SERVER_NAME=REALITY_SNI,
        )
        cls.proc = subprocess.Popen(
            [sys.executable, CORE_PY],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                req = urllib.request.Request(cls.base + "/health")
                with urllib.request.urlopen(req, timeout=5):
                    return
            except OSError:
                if cls.proc.poll() is not None:
                    out = cls.proc.stdout.read().decode()
                    raise RuntimeError(f"core exited early:\n{out}")
                time.sleep(0.1)
        raise RuntimeError("core did not come up in time")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def call_as(self, token, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def panel(self, method, path, body=None):
        return self.call_as(PANEL_TOKEN, method, path, body)

    def fetch_sub(self, token):
        req = urllib.request.Request(self.base + f"/sub/{token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def _events_of(self, kind, user_id):
        code, obj = self.panel("GET", "/events")
        self.assertEqual(code, 200, obj)
        return [
            e for e in obj["events"]
            if e["kind"] == kind
            and e["payload"].get("user_id") == user_id
        ]

    def test_flag_sets_fields_and_writes_the_event(self):
        code, root = self.panel("POST", "/admin/roots",
                                {"display_name": "Watched Root"})
        self.assertEqual(code, 201, root)
        user_id = root["user"]["id"]
        code, obj = self.panel(
            "POST", f"/admin/users/{user_id}/flag",
            {"reason": "reset right after the segment burned"})
        self.assertEqual(code, 200, obj)
        self.assertEqual(obj["user"]["flagged"], 1)
        self.assertEqual(obj["user"]["flag_reason"],
                         "reset right after the segment burned")
        self.assertIsNotNone(obj["user"]["flagged_at"])
        # The panel's list carries the flag fields and the signals.
        code, obj = self.panel("GET", "/admin/users")
        self.assertEqual(code, 200, obj)
        mine = [u for u in obj["users"] if u["id"] == user_id]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["flagged"], 1)
        self.assertEqual(mine[0]["flag_reason"],
                         "reset right after the segment burned")
        self.assertEqual(mine[0]["signals"]["children"], 0)
        self.assertEqual(mine[0]["signals"]["resets"], 0)
        self.assertEqual(mine[0]["signals"]["strikes"], 0)
        self.assertIsNone(mine[0]["signals"]["last_activity"])
        events = self._events_of("user_flagged", user_id)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["reason"],
                         "reset right after the segment burned")

    def test_unflag_clears_fields_and_writes_the_event(self):
        code, root = self.panel("POST", "/admin/roots",
                                {"display_name": "Cleared Root"})
        self.assertEqual(code, 201, root)
        user_id = root["user"]["id"]
        code, _ = self.panel("POST", f"/admin/users/{user_id}/flag",
                             {"reason": "worth a look"})
        self.assertEqual(code, 200)
        code, obj = self.panel("POST",
                               f"/admin/users/{user_id}/unflag")
        self.assertEqual(code, 200, obj)
        self.assertEqual(obj["user"]["flagged"], 0)
        self.assertIsNone(obj["user"]["flag_reason"])
        self.assertIsNone(obj["user"]["flagged_at"])
        self.assertEqual(
            len(self._events_of("user_flagged", user_id)), 1)
        self.assertEqual(
            len(self._events_of("user_unflagged", user_id)), 1)
        # Unflagging a ghost is a 404, not a crash.
        code, _ = self.panel("POST", "/admin/users/9999/unflag")
        self.assertEqual(code, 404)

    def test_flag_without_a_reason_is_refused(self):
        code, root = self.panel("POST", "/admin/roots",
                                {"display_name": "Reasonless Root"})
        self.assertEqual(code, 201, root)
        user_id = root["user"]["id"]
        for body in ({}, {"reason": ""}, {"reason": "   "},
                     {"reason": 42}):
            code, obj = self.panel(
                "POST", f"/admin/users/{user_id}/flag", body)
            self.assertEqual(code, 400, (body, obj))
        code, obj = self.panel("GET", "/admin/users")
        mine = [u for u in obj["users"] if u["id"] == user_id]
        self.assertEqual(mine[0]["flagged"], 0)
        self.assertEqual(self._events_of("user_flagged", user_id), [])
        # Flagging a ghost is a 404, not a crash.
        code, _ = self.panel("POST", "/admin/users/9999/flag",
                             {"reason": "ghost"})
        self.assertEqual(code, 404)

    def test_a_flagged_user_works_exactly_as_before(self):
        code, root = self.panel("POST", "/admin/roots",
                                {"display_name": "Flagged Root"})
        self.assertEqual(code, 201, root)
        user_id = root["user"]["id"]
        sub_token = root["links"]["subscription"]
        invite_token = root["links"]["invite"]
        code, _ = self.fetch_sub(sub_token)
        self.assertEqual(code, 200)
        code, obj = self.panel("POST", f"/admin/users/{user_id}/flag",
                               {"reason": "watching, not touching"})
        self.assertEqual(code, 200, obj)
        self.assertEqual(obj["user"]["status"], "active")
        # The subscription still renders…
        code, body = self.fetch_sub(sub_token)
        self.assertEqual(code, 200)
        self.assertTrue(body)
        # …and the invite still registers a child under the
        # flagged user, who shows up in the parent's signals.
        code, obj = self.call_as(
            BOT_TOKEN, "POST", "/telegram/register",
            {"invite_token": invite_token, "telegram_id": 777001,
             "display_name": "Child Of Flagged"})
        self.assertEqual(code, 201, obj)
        code, obj = self.panel("GET", "/admin/users")
        mine = [u for u in obj["users"] if u["id"] == user_id]
        self.assertEqual(mine[0]["signals"]["children"], 1)


class NoUsageBadgeTest(unittest.TestCase):
    """The no-usage badge: an account older than a day that has
    never had a connection on its doors reads idle in the panel's
    user list. It is a computed housekeeping marker — no new
    tracking, no flag fields touched. Boots its own core with a
    panel token, like SuspicionFlagTest."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp.name, "test-core.db")
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = dict(
            os.environ,
            J4M_CORE_TOKEN=TEST_TOKEN,
            J4M_CORE_BOT_TOKEN=BOT_TOKEN,
            J4M_CORE_PANEL_TOKEN=PANEL_TOKEN,
            J4M_CORE_DB=cls.db_path,
            J4M_CORE_PORT=str(cls.port),
            J4M_EDGE_HOST=EDGE_HOST,
            J4M_EDGE_VLESS_PORT=str(EDGE_PORTS["vless"]),
            J4M_EDGE_HYSTERIA2_PORT=str(EDGE_PORTS["hysteria2"]),
            J4M_EDGE_TUIC_PORT=str(EDGE_PORTS["tuic"]),
            J4M_NODE_VLESS_PORT=str(NODE_PORTS["vless"]),
            J4M_NODE_HYSTERIA2_PORT=str(NODE_PORTS["hysteria2"]),
            J4M_NODE_TUIC_PORT=str(NODE_PORTS["tuic"]),
            J4M_REALITY_PUBLIC_KEY=REALITY_PBK,
            J4M_REALITY_SHORT_ID=REALITY_SID,
            J4M_REALITY_SERVER_NAME=REALITY_SNI,
        )
        cls.proc = subprocess.Popen(
            [sys.executable, CORE_PY],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                req = urllib.request.Request(cls.base + "/health")
                with urllib.request.urlopen(req, timeout=5):
                    return
            except OSError:
                if cls.proc.poll() is not None:
                    out = cls.proc.stdout.read().decode()
                    raise RuntimeError(f"core exited early:\n{out}")
                time.sleep(0.1)
        raise RuntimeError("core did not come up in time")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def call_as(self, token, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def panel(self, method, path, body=None):
        return self.call_as(PANEL_TOKEN, method, path, body)

    def make_root(self, name):
        code, obj = self.panel("POST", "/admin/roots",
                               {"display_name": name})
        self.assertEqual(code, 201, obj)
        return obj["user"]

    def listed(self, user_id):
        code, obj = self.panel("GET", "/admin/users")
        self.assertEqual(code, 200, obj)
        mine = [u for u in obj["users"] if u["id"] == user_id]
        self.assertEqual(len(mine), 1)
        return mine[0]

    def backdate(self, user_id, seconds_ago):
        """Move a user's created_at into the past, straight in the
        test DB — the core reads the table fresh on every list, so
        the next GET /admin/users sees the aged account."""
        db = sqlite3.connect(self.db_path, timeout=10)
        try:
            db.execute(
                "UPDATE users SET created_at = ? WHERE id = ?",
                (time.time() - seconds_ago, user_id),
            )
            db.commit()
        finally:
            db.close()

    def test_fresh_user_is_not_idle(self):
        user = self.make_root("Fresh Root")
        row = self.listed(user["id"])
        self.assertIn("usage", row)
        self.assertIsNone(row["usage"]["last_activity"])
        self.assertFalse(row["usage"]["idle"])

    def test_old_silent_user_is_idle(self):
        user = self.make_root("Never Used")
        self.backdate(user["id"], 25 * 3600)
        row = self.listed(user["id"])
        self.assertTrue(row["usage"]["idle"])
        self.assertIsNone(row["usage"]["last_activity"])
        # The badge is not the flag: the flag fields stay untouched.
        self.assertEqual(row["flagged"], 0)
        self.assertIsNone(row["flag_reason"])
        self.assertIsNone(row["flagged_at"])

    def test_user_with_door_activity_is_never_idle(self):
        user = self.make_root("Quiet But Used")
        self.backdate(user["id"], 25 * 3600)
        t = time.time()
        code, obj = self.call_as(TEST_TOKEN, "POST", "/edges/stats", {
            "edge": "edge-1",
            "connections": [
                {"door": user["door_tcp"], "ip": "127.0.0.1",
                 "ts": t},
            ],
        })
        self.assertEqual(code, 200, obj)
        row = self.listed(user["id"])
        self.assertIsNotNone(row["usage"]["last_activity"])
        self.assertFalse(row["usage"]["idle"])

    def test_public_root_is_never_idle(self):
        code, obj = self.panel("POST", "/admin/public-root",
                               {"display_name": "عمومی"})
        self.assertIn(code, (200, 201), obj)
        pub = obj["user"]
        self.assertEqual(pub["is_public_root"], 1)
        self.backdate(pub["id"], 72 * 3600)
        row = self.listed(pub["id"])
        self.assertFalse(row["usage"]["idle"])


class UsageAccountingTest(unittest.TestCase):
    """Usage accounting: the edge's per-door byte deltas land in
    the core's usage ledger under the Athens day of the report, and
    the panel's reads carry per-user today/total bytes plus the
    fleet's day. A user's word is not evidence; these numbers are
    the beta's measuring stick. Boots its own core like
    NoUsageBadgeTest."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp.name, "test-core.db")
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = dict(
            os.environ,
            J4M_CORE_TOKEN=TEST_TOKEN,
            J4M_CORE_BOT_TOKEN=BOT_TOKEN,
            J4M_CORE_PANEL_TOKEN=PANEL_TOKEN,
            J4M_CORE_DB=cls.db_path,
            J4M_CORE_PORT=str(cls.port),
            J4M_EDGE_HOST=EDGE_HOST,
            J4M_EDGE_VLESS_PORT=str(EDGE_PORTS["vless"]),
            J4M_EDGE_HYSTERIA2_PORT=str(EDGE_PORTS["hysteria2"]),
            J4M_EDGE_TUIC_PORT=str(EDGE_PORTS["tuic"]),
            J4M_NODE_VLESS_PORT=str(NODE_PORTS["vless"]),
            J4M_NODE_HYSTERIA2_PORT=str(NODE_PORTS["hysteria2"]),
            J4M_NODE_TUIC_PORT=str(NODE_PORTS["tuic"]),
            J4M_REALITY_PUBLIC_KEY=REALITY_PBK,
            J4M_REALITY_SHORT_ID=REALITY_SID,
            J4M_REALITY_SERVER_NAME=REALITY_SNI,
        )
        cls.proc = subprocess.Popen(
            [sys.executable, CORE_PY],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                req = urllib.request.Request(cls.base + "/health")
                with urllib.request.urlopen(req, timeout=5):
                    return
            except OSError:
                if cls.proc.poll() is not None:
                    out = cls.proc.stdout.read().decode()
                    raise RuntimeError(f"core exited early:\n{out}")
                time.sleep(0.1)
        raise RuntimeError("core did not come up in time")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def call_as(self, token, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def panel(self, method, path, body=None):
        return self.call_as(PANEL_TOKEN, method, path, body)

    def make_root(self, name):
        code, obj = self.panel("POST", "/admin/roots",
                               {"display_name": name})
        self.assertEqual(code, 201, obj)
        return obj["user"]

    def listed(self, user_id):
        code, obj = self.panel("GET", "/admin/users")
        self.assertEqual(code, 200, obj)
        mine = [u for u in obj["users"] if u["id"] == user_id]
        self.assertEqual(len(mine), 1)
        return mine[0]

    def report_usage(self, rows, connections=None):
        code, obj = self.call_as(TEST_TOKEN, "POST", "/edges/stats", {
            "edge": "edge-1",
            "connections": connections or [],
            "usage": rows,
        })
        self.assertEqual(code, 200, obj)

    def test_deltas_from_two_reports_accumulate(self):
        user = self.make_root("Heavy Nephew")
        t = time.time()
        # Two doors of the same user in one report, then a second
        # report: every delta of the one real source lands on the
        # same owner and day. (Since the meter fix the deltas
        # carry their source IP — usage is credited per source
        # under the real-traffic floor.)
        self.report_usage([
            {"door": user["door_tcp"], "ip": "198.51.100.30",
             "up": 1000, "down": 5000, "ts": t},
            {"door": user["door_hy2"], "ip": "198.51.100.30",
             "up": 2000, "down": 6000, "ts": t},
        ])
        self.report_usage([
            {"door": user["door_tcp"], "ip": "198.51.100.30",
             "up": 500, "down": 1500, "ts": t},
        ])
        row = self.listed(user["id"])
        self.assertEqual(row["usage_bytes"], {
            "today_up": 3500, "today_down": 12500,
            "total_up": 3500, "total_down": 12500,
        })

    def test_other_day_delta_lands_in_its_own_row(self):
        import datetime
        from zoneinfo import ZoneInfo
        user = self.make_root("Weekend Visitor")
        old_ts = time.time() - 3 * 86400
        self.report_usage([
            {"door": user["door_tuic"], "ip": "198.51.100.31",
             "up": 777, "down": 888, "ts": old_ts},
        ])
        row = self.listed(user["id"])
        # Not today's bytes — but fully inside the totals.
        self.assertEqual(row["usage_bytes"]["today_up"], 0)
        self.assertEqual(row["usage_bytes"]["today_down"], 0)
        self.assertEqual(row["usage_bytes"]["total_up"], 777)
        self.assertEqual(row["usage_bytes"]["total_down"], 888)
        # And the ledger row carries that day's Athens date.
        expected_day = datetime.datetime.fromtimestamp(
            old_ts, ZoneInfo("Europe/Athens")).date().isoformat()
        db = sqlite3.connect(self.db_path, timeout=10)
        try:
            days = [r[0] for r in db.execute(
                "SELECT day FROM usage_daily WHERE user_id = ?",
                (user["id"],))]
        finally:
            db.close()
        self.assertEqual(days, [expected_day])

    def test_report_without_usage_changes_nothing(self):
        user = self.make_root("Quiet Cousin")
        t = time.time()
        # The pre-accounting report shape: connections only.
        code, obj = self.call_as(TEST_TOKEN, "POST", "/edges/stats", {
            "edge": "edge-1",
            "connections": [
                {"door": user["door_tcp"], "ip": "127.0.0.1",
                 "ts": t},
            ],
        })
        self.assertEqual(code, 200, obj)
        # A usage row for a door nobody owns attributes to nobody.
        self.report_usage([
            {"door": 29999, "up": 10 ** 9, "down": 10 ** 9, "ts": t},
        ])
        row = self.listed(user["id"])
        self.assertEqual(row["usage_bytes"], {
            "today_up": 0, "today_down": 0,
            "total_up": 0, "total_down": 0,
        })

    def test_fleet_totals_in_admin_stats(self):
        code, before = self.panel("GET", "/admin/stats")
        self.assertEqual(code, 200, before)
        user = self.make_root("Fleet Contributor")
        t = time.time()
        self.report_usage([
            {"door": user["door_tcp"], "ip": "198.51.100.32",
             "up": 4000, "down": 9000, "ts": t},
        ])
        code, after = self.panel("GET", "/admin/stats")
        self.assertEqual(code, 200, after)
        self.assertEqual(
            after["usage"]["today_up"] - before["usage"]["today_up"],
            4000)
        self.assertEqual(
            after["usage"]["today_down"]
            - before["usage"]["today_down"],
            9000)

    def test_scanner_noise_is_not_usage(self):
        """The owner's ruling of 29 Dec 2026: knocking is not
        usage. The production pattern — many sources shouting up
        a door with nothing back down (failed handshakes), two-way
        trickles that stay under the floor even repeated, and one
        large unattributed row from an old edge — must leave the
        user's ledger at exactly zero, however often it repeats.
        Before this fix exactly these bytes showed up as
        kilobytes of "usage" on accounts that never connected."""
        user = self.make_root("Scanned Silently")
        t = time.time()
        rows = []
        for n in range(1, 8):
            rows.append({"door": user["door_tcp"],
                         "ip": f"192.0.2.{n}", "up": 400,
                         "down": 0, "ts": t})
            rows.append({"door": user["door_tcp"],
                         "ip": f"198.51.100.{n}", "up": 120,
                         "down": 120, "ts": t})
        rows.append({"door": user["door_tcp"], "up": 90000,
                     "down": 90000, "ts": t})
        for _ in range(3):
            self.report_usage(rows)
        row = self.listed(user["id"])
        self.assertEqual(row["usage_bytes"], {
            "today_up": 0, "today_down": 0,
            "total_up": 0, "total_down": 0,
        })

    def test_real_session_counts_in_full_once_it_proves_itself(self):
        """Qualification reads the source's DAY total, not each
        60-second delta: a session whose first report is a small
        handshake counts nothing yet; once its day total clears
        the floor, the ledger takes the FULL total — the small
        first delta included — and later deltas add only
        themselves, never a second helping of the bytes that
        qualified the source."""
        user = self.make_root("Slow Starter")
        t = time.time()
        door = user["door_tcp"]
        ip = "203.0.113.40"
        self.report_usage([
            {"door": door, "ip": ip, "up": 200, "down": 100,
             "ts": t},
        ])
        row = self.listed(user["id"])
        self.assertEqual(row["usage_bytes"]["total_up"], 0)
        self.assertEqual(row["usage_bytes"]["total_down"], 0)
        self.report_usage([
            {"door": door, "ip": ip, "up": 5000, "down": 9000,
             "ts": t},
        ])
        row = self.listed(user["id"])
        self.assertEqual(row["usage_bytes"], {
            "today_up": 5200, "today_down": 9100,
            "total_up": 5200, "total_down": 9100,
        })
        self.report_usage([
            {"door": door, "ip": ip, "up": 100, "down": 100,
             "ts": t},
        ])
        row = self.listed(user["id"])
        self.assertEqual(row["usage_bytes"]["total_up"], 5300)
        self.assertEqual(row["usage_bytes"]["total_down"], 9200)

    def test_mixed_noise_and_real_traffic_on_one_door(self):
        """The production picture of 29 Dec 2026 on one door: a
        rain of scanner knocks (up-only, and a two-way trickle
        under the floor) beside one real household. The ledger
        takes the household's bytes and nothing else."""
        user = self.make_root("One Real Household")
        t = time.time()
        door = user["door_tcp"]
        self.report_usage([
            {"door": door, "ip": "192.0.2.50", "up": 60000,
             "down": 0, "ts": t},
            {"door": door, "ip": "192.0.2.51", "up": 300,
             "down": 300, "ts": t},
            {"door": door, "ip": "203.0.113.60", "up": 8000,
             "down": 20000, "ts": t},
        ])
        row = self.listed(user["id"])
        self.assertEqual(row["usage_bytes"], {
            "today_up": 8000, "today_down": 20000,
            "total_up": 8000, "total_down": 20000,
        })

    def test_fleet_day_equals_the_sum_of_qualified_users(self):
        """The dashboard's fleet line and the per-user numbers
        are two reads of one ledger: after a mixed report the
        fleet's day grows by exactly the one qualified user's
        bytes, and the sum over the listed users' today-bytes
        equals the fleet figure outright."""
        code, before = self.panel("GET", "/admin/stats")
        self.assertEqual(code, 200, before)
        real = self.make_root("Fleet Real")
        noisy = self.make_root("Fleet Noise")
        t = time.time()
        self.report_usage([
            {"door": real["door_tcp"], "ip": "203.0.113.70",
             "up": 4000, "down": 9000, "ts": t},
            {"door": noisy["door_tcp"], "ip": "192.0.2.70",
             "up": 50000, "down": 0, "ts": t},
            {"door": noisy["door_hy2"], "ip": "192.0.2.71",
             "up": 200, "down": 200, "ts": t},
        ])
        code, after = self.panel("GET", "/admin/stats")
        self.assertEqual(code, 200, after)
        self.assertEqual(
            after["usage"]["today_up"] - before["usage"]["today_up"],
            4000)
        self.assertEqual(
            after["usage"]["today_down"]
            - before["usage"]["today_down"],
            9000)
        code, obj = self.panel("GET", "/admin/users")
        self.assertEqual(code, 200, obj)
        sum_up = sum(u["usage_bytes"]["today_up"]
                     for u in obj["users"])
        sum_down = sum(u["usage_bytes"]["today_down"]
                       for u in obj["users"])
        self.assertEqual(sum_up, after["usage"]["today_up"])
        self.assertEqual(sum_down, after["usage"]["today_down"])


class WsArmedCoreTest(unittest.TestCase):
    """Fix 1 groundwork (30 Dec 2026): with J4M_WS_ENABLED=1 and a
    service domain + secret path in the environment, the core arms
    the second VLESS wire shape — subscriptions gain the WS link
    and the node config carries the armed block. Documentation
    values only, like every fixture in this file."""

    WS_DOMAIN = "svc.example.invalid"
    WS_PATH = "/ws-0123456789abcdef0123456789abcdef"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp.name, "test-core-ws.db")
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = dict(
            os.environ,
            J4M_CORE_TOKEN=TEST_TOKEN,
            J4M_CORE_DB=cls.db_path,
            J4M_CORE_PORT=str(cls.port),
            J4M_EDGE_HOST=EDGE_HOST,
            J4M_REALITY_PUBLIC_KEY=REALITY_PBK,
            J4M_REALITY_SHORT_ID=REALITY_SID,
            J4M_REALITY_SERVER_NAME=REALITY_SNI,
            J4M_WS_ENABLED="1",
            J4M_WS_DOMAIN=cls.WS_DOMAIN,
            J4M_WS_PATH=cls.WS_PATH,
            J4M_WS_PORT="8443",
        )
        cls.proc = subprocess.Popen(
            [sys.executable, CORE_PY],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                req = urllib.request.Request(cls.base + "/health")
                with urllib.request.urlopen(req, timeout=5) as resp:
                    if resp.status == 200:
                        return
            except OSError:
                if cls.proc.poll() is not None:
                    out = cls.proc.stdout.read().decode()
                    raise RuntimeError(f"core exited early:\n{out}")
                time.sleep(0.1)
        raise RuntimeError("core did not come up in time")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method)
        req.add_header("Authorization", f"Bearer {TEST_TOKEN}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_armed_ws_block_and_four_link_bundle(self):
        code, root = self.call(
            "POST", "/admin/roots", {"display_name": "Root WS"}
        )
        self.assertEqual(code, 201, root)
        token = root["links"]["subscription"]

        req = urllib.request.Request(self.base + f"/sub/{token}")
        with urllib.request.urlopen(req, timeout=5) as resp:
            bundle = base64.b64decode(resp.read().decode()).decode()
        links = bundle.split("\n")
        # sing-box is the default engine here: three protocol links
        # plus the WS shape riding second.
        self.assertEqual(len(links), 4)
        ws_parts = urlparse(links[1])
        self.assertEqual(ws_parts.scheme, "vless")
        self.assertEqual(ws_parts.hostname, self.WS_DOMAIN)
        self.assertEqual(ws_parts.port, 8443)
        q = {k: v[0] for k, v in parse_qs(ws_parts.query).items()}
        self.assertEqual(q["security"], "tls")
        self.assertEqual(q["type"], "ws")
        self.assertEqual(q["host"], self.WS_DOMAIN)
        self.assertEqual(q["sni"], self.WS_DOMAIN)
        self.assertEqual(q["path"], self.WS_PATH)
        # The plain VLESS link stays first and stays flow-less.
        plain_q = {
            k: v[0]
            for k, v in parse_qs(urlparse(links[0]).query).items()
        }
        self.assertEqual(plain_q["security"], "reality")
        self.assertNotIn("flow", plain_q)

        code, cfg = self.call("GET", "/nodes/config")
        self.assertEqual(code, 200)
        self.assertEqual(cfg["ws"]["enabled"], True)
        self.assertEqual(cfg["ws"]["server_name"], self.WS_DOMAIN)
        self.assertEqual(cfg["ws"]["path"], self.WS_PATH)
        self.assertEqual(cfg["ws"]["port"], 8443)


if __name__ == "__main__":
    unittest.main()
