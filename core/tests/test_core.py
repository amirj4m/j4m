#!/usr/bin/env python3
"""End-to-end tests for the J4M core service.

Boots the real core on a local port with a throwaway token and a temp
database, then drives it over HTTP exactly like the bot/panel will.
Standard library only:  python3 -m unittest core.tests.test_core -v
"""

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
CORE_PY = os.path.join(REPO_ROOT, "core", "j4m_core.py")
TEST_TOKEN = "throwaway-test-token"  # test-only value, never a real secret


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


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
            J4M_CORE_DB=cls.db_path,
            J4M_CORE_PORT=str(cls.port),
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

    def make_root(self, name="Root"):
        code, obj = self.call("POST", "/admin/roots", {"display_name": name})
        self.assertEqual(code, 201, obj)
        return obj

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

    def test_unauthorized_is_rejected(self):
        req = urllib.request.Request(self.base + "/events", method="GET")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.fail(f"expected 401, got {resp.status}")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 401)


if __name__ == "__main__":
    unittest.main()
