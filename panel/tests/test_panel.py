#!/usr/bin/env python3
"""End-to-end tests for the J4M admin panel (stage 7).

Boots the real core and the real panel on local ports, then drives
the panel over HTTP the way the operator's browser will: log in,
read the dashboard, add a cost until the EUR 50 alarm shows, revoke
a user and watch the core agree. Standard library only:
    python3 -m unittest panel.tests.test_panel -v
"""

import http.cookiejar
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
PANEL_PY = os.path.join(REPO_ROOT, "panel", "j4m_panel.py")
# Test-only values, never real secrets.
CORE_TOKEN = "throwaway-core-token"
PANEL_TOKEN = "throwaway-panel-token"
PANEL_PASSWORD = "throwaway-panel-password"
EYE_TOKEN = CORE_TOKEN + "-eye"
EDGE_HOST = "edge1.example.invalid"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_up(url, proc, label):
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            req = urllib.request.Request(url)
            with urllib.request.urlopen(req, timeout=5):
                return
        except urllib.error.HTTPError:
            return  # any HTTP answer means the server is up
        except OSError:
            if proc.poll() is not None:
                out = proc.stdout.read().decode()
                raise RuntimeError(f"{label} exited early:\n{out}")
            time.sleep(0.1)
    raise RuntimeError(f"{label} did not come up in time")


class PanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.core_port = free_port()
        cls.panel_port = free_port()
        cls.core_base = f"http://127.0.0.1:{cls.core_port}"
        cls.panel_base = f"http://127.0.0.1:{cls.panel_port}"
        core_env = dict(
            os.environ,
            J4M_CORE_TOKEN=CORE_TOKEN,
            J4M_CORE_EYE_TOKEN=EYE_TOKEN,
            J4M_CORE_PANEL_TOKEN=PANEL_TOKEN,
            J4M_CORE_DB=os.path.join(cls.tmp.name, "test-core.db"),
            J4M_CORE_PORT=str(cls.core_port),
            J4M_EDGE_HOST=EDGE_HOST,
            J4M_EDGE_VLESS_PORT="11443",
            J4M_EDGE_HYSTERIA2_PORT="11443",
            J4M_EDGE_TUIC_PORT="11843",
            J4M_NODE_VLESS_PORT="10443",
            J4M_NODE_HYSTERIA2_PORT="10443",
            J4M_NODE_TUIC_PORT="10843",
            J4M_REALITY_PUBLIC_KEY=
            "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
            J4M_REALITY_SHORT_ID="0123456789abcdef",
            J4M_REALITY_SERVER_NAME="www.example.com",
        )
        cls.core_proc = subprocess.Popen(
            [sys.executable, CORE_PY], env=core_env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        wait_up(cls.core_base + "/health", cls.core_proc, "core")
        panel_env = dict(
            os.environ,
            J4M_PANEL_CORE_URL=cls.core_base,
            J4M_PANEL_TOKEN=PANEL_TOKEN,
            J4M_PANEL_PASSWORD=PANEL_PASSWORD,
            J4M_PANEL_PORT=str(cls.panel_port),
        )
        cls.panel_proc = subprocess.Popen(
            [sys.executable, PANEL_PY], env=panel_env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        wait_up(cls.panel_base + "/login", cls.panel_proc, "panel")

    @classmethod
    def tearDownClass(cls):
        for proc in (cls.panel_proc, cls.core_proc):
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        cls.tmp.cleanup()

    # -- helpers ------------------------------------------------------
    def core_call(self, method, path, body=None, token=CORE_TOKEN):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.core_base + path, data=data,
                                     method=method)
        req.add_header("Authorization", f"Bearer {token}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def browser(self):
        jar = http.cookiejar.CookieJar()
        return urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(jar))

    def login(self, opener):
        data = f"password={PANEL_PASSWORD}".encode()
        req = urllib.request.Request(self.panel_base + "/login",
                                     data=data, method="POST")
        with opener.open(req, timeout=5) as resp:
            return resp.status, resp.read().decode()

    def get(self, opener, path):
        req = urllib.request.Request(self.panel_base + path)
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def post(self, opener, path, fields):
        data = "&".join(f"{k}={v}" for k, v in fields.items()).encode()
        req = urllib.request.Request(self.panel_base + path, data=data,
                                     method="POST")
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    # -- tests --------------------------------------------------------
    def test_login_required_and_wrong_password_rejected(self):
        opener = self.browser()
        code, body = self.get(opener, "/")
        self.assertIn("Log in", body)  # bounced to the login page
        data = "password=not-the-password".encode()
        req = urllib.request.Request(self.panel_base + "/login",
                                     data=data, method="POST")
        try:
            with opener.open(req, timeout=5) as resp:
                code, body = resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            code, body = e.code, e.read().decode()
        self.assertEqual(code, 403)
        self.assertIn("Wrong password", body)

    def test_dashboard_and_cost_alarm(self):
        opener = self.browser()
        code, _ = self.login(opener)
        self.assertEqual(code, 200)
        code, body = self.get(opener, "/")
        self.assertEqual(code, 200)
        self.assertIn("Dashboard", body)
        self.assertNotIn("COST ALARM", body)
        # A EUR 60 monthly cost crosses the line; the dashboard must
        # show the alarm on the next read.
        code, _ = self.post(opener, "/costs", {
            "label": "big box", "amount_eur": "60",
            "period": "monthly", "renewal_date": "", "node_id": ""})
        self.assertEqual(code, 200)
        code, body = self.get(opener, "/")
        self.assertIn("COST ALARM", body)
        code, body = self.get(opener, "/costs")
        self.assertIn("big box", body)

    def test_live_section_shows_door_attributed_ips(self):
        # A user with doors; the edge reports two households on the
        # user's TCP door, each moving real two-way traffic: the
        # dashboard must attribute both IPs to the user. (The
        # report carries the usage half too — since the
        # real-traffic floor, the live section shows counted IPs,
        # and a bare connection alone no longer appears there.)
        code, root = self.core_call(
            "POST", "/admin/roots", {"display_name": "Live User"})
        self.assertEqual(code, 201, root)
        ucode = root["user"]["user_code"]
        door = root["user"]["door_tcp"]
        import time as _time
        t = _time.time()
        code, _ = self.core_call("POST", "/edges/stats", {
            "edge": "edge-1",
            "connections": [
                {"door": door, "ip": "198.51.100.9", "ts": t},
                {"door": door, "ip": "198.51.100.10", "ts": t}],
            "usage": [
                {"door": door, "ip": "198.51.100.9", "up": 4096,
                 "down": 4096, "ts": t},
                {"door": door, "ip": "198.51.100.10", "up": 4096,
                 "down": 4096, "ts": t}]})
        self.assertEqual(code, 200)
        opener = self.browser()
        self.login(opener)
        code, body = self.get(opener, "/")
        self.assertEqual(code, 200)
        self.assertIn("Live source IPs", body)
        self.assertIn(ucode, body)
        self.assertIn("198.51.100.9", body)

    def test_updates_page(self):
        opener = self.browser()
        self.login(opener)
        code, body = self.get(opener, "/updates")
        self.assertEqual(code, 200)
        self.assertIn("singbox", body)
        self.assertIn("xray", body)
        self.assertIn("not checked yet", body)
        self.assertIn("Check now", body)

    def test_edges_page_and_dashboard_fleet(self):
        # An edge pulses, registers as green's standby, and the eye
        # starts failing it: suspect, on both screens.
        code, _ = self.core_call(
            "POST", "/edges/heartbeat",
            {"edge": "panel-edge", "target_ok": True})
        self.assertEqual(code, 200)
        code, obj = self.core_call("POST", "/admin/edges", {
            "name": "panel-edge", "host": "panel.example.invalid",
            "vless_port": 443, "hysteria2_port": 443,
            "tuic_port": 8443, "segment": "green", "role": "standby"})
        self.assertIn(code, (200, 201), obj)
        code, _ = self.core_call(
            "POST", "/eye/report",
            {"edge": "panel-edge", "reachable": False,
             "latency_ms": None},
            token=EYE_TOKEN)
        self.assertEqual(code, 200)
        opener = self.browser()
        self.login(opener)
        code, body = self.get(opener, "/edges")
        self.assertEqual(code, 200)
        for needle in ("panel-edge", "panel.example.invalid",
                       "standby", "suspect", "FAILING"):
            self.assertIn(needle, body)
        # The dashboard carries the fleet strip and the events.
        code, body = self.get(opener, "/")
        self.assertEqual(code, 200)
        self.assertIn("panel-edge", body)
        self.assertIn("edge_verdict", body)
        # The page sits behind the login like every other.
        code, body = self.get(self.browser(), "/edges")
        self.assertIn("Log in", body)

    def test_edges_page_shows_each_eye_separately(self):
        # The real-phone fix: two eyes witness one edge; the page
        # shows each eye's own line under the aggregate, so a
        # healthy eye cannot mask a failing one.
        code, _ = self.core_call(
            "POST", "/edges/heartbeat",
            {"edge": "panel-two-eyes", "target_ok": True})
        self.assertEqual(code, 200)
        code, obj = self.core_call("POST", "/admin/edges", {
            "name": "panel-two-eyes",
            "host": "twoeyes.example.invalid",
            "vless_port": 443, "hysteria2_port": 443,
            "tuic_port": 8443, "segment": "green", "role": "standby"})
        self.assertIn(code, (200, 201), obj)
        code, _ = self.core_call(
            "POST", "/eye/report",
            {"edge": "panel-two-eyes", "reachable": True,
             "latency_ms": 42, "eye_id": "eye-athens"},
            token=EYE_TOKEN)
        self.assertEqual(code, 200)
        code, _ = self.core_call(
            "POST", "/eye/report",
            {"edge": "panel-two-eyes", "reachable": False,
             "latency_ms": None, "eye_id": "eye-iran"},
            token=EYE_TOKEN)
        self.assertEqual(code, 200)
        opener = self.browser()
        self.login(opener)
        code, body = self.get(opener, "/edges")
        self.assertEqual(code, 200)
        self.assertIn("eye eye-athens: reaches it (42.0 ms)", body)
        self.assertIn("eye eye-iran: FAILING", body)

    def test_revoke_user_through_panel(self):
        code, root = self.core_call(
            "POST", "/admin/roots", {"display_name": "Panel Victim"})
        self.assertEqual(code, 201, root)
        user_id = root["user"]["id"]
        opener = self.browser()
        self.login(opener)
        code, body = self.get(opener, "/users")
        self.assertEqual(code, 200)
        self.assertIn("Panel Victim", body)
        code, _ = self.post(opener, f"/users/{user_id}/revoke", {})
        self.assertEqual(code, 200)
        code, obj = self.core_call("GET", f"/users/{user_id}")
        self.assertEqual(code, 200, obj)
        self.assertEqual(obj["user"]["status"], "revoked")


    def test_flagged_view_and_panel_flag_actions(self):
        # Two users: one flagged through the core API, one left
        # alone. The flagged view must show the first with its
        # reason and must not show the second at all.
        code, watched = self.core_call(
            "POST", "/admin/roots", {"display_name": "Watched User"})
        self.assertEqual(code, 201, watched)
        watched_id = watched["user"]["id"]
        code, plain = self.core_call(
            "POST", "/admin/roots", {"display_name": "Plain User"})
        self.assertEqual(code, 201, plain)
        plain_id = plain["user"]["id"]
        code, obj = self.core_call(
            "POST", f"/admin/users/{watched_id}/flag",
            {"reason": "reset right after a burn"})
        self.assertEqual(code, 200, obj)
        opener = self.browser()
        self.login(opener)
        code, body = self.get(opener, "/flagged")
        self.assertEqual(code, 200)
        self.assertIn("Watched User", body)
        self.assertIn("reset right after a burn", body)
        self.assertNotIn("Plain User", body)
        # The users list carries the marker and the reason too.
        code, body = self.get(opener, "/users")
        self.assertEqual(code, 200)
        self.assertIn("FLAGGED", body)
        # Flagging from the panel itself: the form on the users
        # page posts a reason to the core.
        code, _ = self.post(opener, f"/users/{plain_id}/flag",
                            {"reason": "worth-a-look"})
        self.assertEqual(code, 200)
        code, body = self.get(opener, "/flagged")
        self.assertIn("Plain User", body)
        self.assertIn("worth-a-look", body)
        # Unflagging from the flagged view takes the user off it,
        # and the flag costs them nothing: still active.
        code, _ = self.post(opener, f"/users/{plain_id}/unflag",
                            {"next": "/flagged"})
        self.assertEqual(code, 200)
        code, body = self.get(opener, "/flagged")
        self.assertNotIn("Plain User", body)
        code, obj = self.core_call("GET", f"/users/{plain_id}")
        self.assertEqual(code, 200, obj)
        self.assertEqual(obj["user"]["status"], "active")
        self.assertEqual(obj["user"]["flagged"], 0)
        # The flagged page sits behind the login like every other.
        code, body = self.get(self.browser(), "/flagged")
        self.assertIn("Log in", body)

    def test_idle_badge_on_users_page_not_on_flagged(self):
        # One account aged past a day without ever connecting, and
        # one fresh account. The aged one wears the grey no-usage
        # badge on the users page (and is counted in the header);
        # the fresh one does not; neither belongs on /flagged —
        # idle is housekeeping, not suspicion.
        code, aged = self.core_call(
            "POST", "/admin/roots", {"display_name": "Idle User"})
        self.assertEqual(code, 201, aged)
        aged_id = aged["user"]["id"]
        code, fresh = self.core_call(
            "POST", "/admin/roots", {"display_name": "Fresh User"})
        self.assertEqual(code, 201, fresh)
        db = sqlite3.connect(
            os.path.join(self.tmp.name, "test-core.db"), timeout=10)
        try:
            db.execute(
                "UPDATE users SET created_at = ? WHERE id = ?",
                (time.time() - 25 * 3600, aged_id),
            )
            db.commit()
        finally:
            db.close()
        # The core agrees on the computed marker.
        code, obj = self.core_call("GET", "/admin/users")
        self.assertEqual(code, 200, obj)
        by_id = {u["id"]: u for u in obj["users"]}
        self.assertTrue(by_id[aged_id]["usage"]["idle"])
        self.assertFalse(by_id[fresh["user"]["id"]]["usage"]["idle"])
        opener = self.browser()
        self.login(opener)
        code, body = self.get(opener, "/users")
        self.assertEqual(code, 200)
        self.assertIn("Idle User", body)
        self.assertIn("Fresh User", body)
        badge = '<span class="idle">بدون مصرف</span>'
        self.assertEqual(body.count(badge), 1)
        self.assertIn("1 idle (بدون مصرف)", body)
        # Idle is not suspicion: the flagged page stays clean.
        code, body = self.get(opener, "/flagged")
        self.assertEqual(code, 200)
        self.assertNotIn("Idle User", body)

    def test_usage_bytes_on_users_page_and_dashboard(self):
        # Usage accounting: byte deltas from one real source on a
        # user's doors show on the users page in readable units —
        # today and total — and the dashboard carries the fleet's
        # day. (Since the meter fix, usage is credited per source
        # under the real-traffic floor, so the report carries the
        # source IP a real session would have.)
        code, root = self.core_call(
            "POST", "/admin/roots", {"display_name": "Data User"})
        self.assertEqual(code, 201, root)
        user = root["user"]
        t = time.time()
        code, obj = self.core_call("POST", "/edges/stats", {
            "edge": "edge-1",
            "connections": [],
            "usage": [
                {"door": user["door_tcp"], "ip": "198.51.100.20",
                 "up": 2_000_000, "down": 3_500_000, "ts": t},
            ],
        })
        self.assertEqual(code, 200, obj)
        # The core's own read agrees, in raw bytes.
        code, obj = self.core_call("GET", "/admin/users")
        self.assertEqual(code, 200, obj)
        mine = [u for u in obj["users"] if u["id"] == user["id"]]
        self.assertEqual(mine[0]["usage_bytes"], {
            "today_up": 2_000_000, "today_down": 3_500_000,
            "total_up": 2_000_000, "total_down": 3_500_000,
        })
        opener = self.browser()
        self.login(opener)
        code, body = self.get(opener, "/users")
        self.assertEqual(code, 200)
        self.assertIn("Data User", body)
        # 3_500_000 B = 3.3 MB down, 2_000_000 B = 1.9 MB up.
        self.assertIn("today ↓ 3.3 MB · ↑ 1.9 MB", body)
        self.assertIn("total ↓ 3.3 MB · ↑ 1.9 MB", body)
        code, body = self.get(opener, "/")
        self.assertEqual(code, 200)
        self.assertIn("Data served today: ↓ 3.3 MB · ↑ 1.9 MB", body)


if __name__ == "__main__":
    unittest.main()
