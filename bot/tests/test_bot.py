#!/usr/bin/env python3
"""End-to-end tests for the J4M Telegram bot.

The bot logic runs in-process against a FakeTransport (no Telegram
network), but the core is the REAL core service booted on a local
port with a temp database — so registration, binding, resets and
cooldowns are exercised exactly as production will run them.
Standard library only:  python3 -m unittest bot.tests.test_bot -v
"""

import importlib.util
import itertools
import json
import os
import socket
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
BOT_PY = os.path.join(REPO_ROOT, "bot", "j4m_bot.py")

MAIN_TOKEN = "throwaway-main-token"  # test-only values, never real
BOT_CORE_TOKEN = "throwaway-bot-token"
BOT_USERNAME = "j4m_test_bot"
# The eye credential the test core is booted with; the removal
# tests assert the bot never delivers this value to anyone.
EYE_TOKEN_VALUE = "bot-test-eye-token"
SUB_BASE = "http://sub.example.invalid"
ADMIN_TID = 424242

_spec = importlib.util.spec_from_file_location("j4m_bot", BOT_PY)
j4m_bot = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(j4m_bot)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class FakeTransport:
    """Records everything the bot sends; answers callbacks silently."""

    def __init__(self):
        self.sent = []  # {"chat_id", "text", "markup"}
        self.answered = []

    def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append(
            {"chat_id": chat_id, "text": text, "markup": reply_markup}
        )

    def answer_callback(self, callback_id, text=None):
        self.answered.append(callback_id)

    def texts(self):
        return [m["text"] for m in self.sent]

    def all_text(self):
        return "\n".join(self.texts())

    def clear(self):
        self.sent.clear()
        self.answered.clear()


class BotTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = dict(
            os.environ,
            J4M_CORE_TOKEN=MAIN_TOKEN,
            J4M_CORE_BOT_TOKEN=BOT_CORE_TOKEN,
            J4M_CORE_DB=os.path.join(cls.tmp.name, "test-core.db"),
            J4M_CORE_PORT=str(cls.port),
            J4M_EDGE_HOST="edge1.example.invalid",
            J4M_CORE_EYE_TOKEN=EYE_TOKEN_VALUE,
            J4M_REALITY_PUBLIC_KEY=(
                "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
            ),
            J4M_REALITY_SHORT_ID="0123456789abcdef",
            J4M_REALITY_SERVER_NAME="www.example.com",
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

    def setUp(self):
        self.transport = FakeTransport()
        self.bot = j4m_bot.Bot(
            core=j4m_bot.CoreClient(self.base, BOT_CORE_TOKEN),
            transport=self.transport,
            username=BOT_USERNAME,
            admin_ids=[ADMIN_TID],
            sub_base=SUB_BASE,
        )
        self._ids = itertools.count(1)
        # A main-token client for test-side administration/inspection.
        self.admin_core = j4m_bot.CoreClient(self.base, MAIN_TOKEN)

    # -- raw core helpers (main token) ----------------------------------
    def raw(self, method, path, body=None, token=MAIN_TOKEN):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def make_root(self, name):
        code, obj = self.raw("POST", "/admin/roots", {"display_name": name})
        self.assertEqual(code, 201, obj)
        return obj

    def fetch_sub(self, token):
        req = urllib.request.Request(self.base + f"/sub/{token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status
        except urllib.error.HTTPError as e:
            return e.code

    def root_created_count(self):
        code, obj = self.raw("GET", "/events")
        self.assertEqual(code, 200)
        return len(
            [e for e in obj["events"] if e["kind"] == "root_created"]
        )

    # -- update builders ---------------------------------------------------
    def msg(self, tid, text, first_name="Sara"):
        return {
            "update_id": next(self._ids),
            "message": {
                "message_id": 1,
                "from": {"id": tid, "first_name": first_name},
                "chat": {"id": tid},
                "text": text,
            },
        }

    def cb(self, tid, data):
        return {
            "update_id": next(self._ids),
            "callback_query": {
                "id": f"cb-{next(self._ids)}",
                "from": {"id": tid},
                "message": {"chat": {"id": tid}, "message_id": 7},
                "data": data,
            },
        }

    def register_via_bot(self, tid, invite_token, name="Sara"):
        self.bot.handle_update(
            self.msg(tid, f"/start {invite_token}", name)
        )
        state = self.bot.core.telegram_state(tid)
        self.assertIsNotNone(state)
        return state

    # -- the tests ---------------------------------------------------------

    def make_public_root(self):
        code, obj = self.raw(
            "POST", "/admin/public-root", {"display_name": "عمومی"}
        )
        self.assertIn(code, (200, 201), obj)
        return obj["user"]

    def button_datas(self):
        markups = [m["markup"] for m in self.transport.sent if m["markup"]]
        return [
            btn["callback_data"]
            for kb in markups
            for row in kb["inline_keyboard"]
            for btn in row
            if "callback_data" in btn
        ]

    def url_buttons(self):
        markups = [m["markup"] for m in self.transport.sent if m["markup"]]
        return [
            btn
            for kb in markups
            for row in kb["inline_keyboard"]
            for btn in row
            if "url" in btn
        ]

    # -- stage 6.5: the front-door question and the yellow door ---------

    def test_start_without_invite_asks_referral_question(self):
        self.bot.handle_update(self.msg(1001, "/start"))
        self.assertIn("از طرف کسی معرفی شدی؟", self.transport.all_text())
        datas = self.button_datas()
        self.assertIn("ref_yes", datas)
        self.assertIn("ref_no", datas)
        # Asked, but not registered: the question alone mints nobody.
        self.assertIsNone(self.bot.core.telegram_state(1001))

    def test_no_public_root_means_walkin_closed(self):
        # Runs before any test that creates the public root (shared
        # class DB, alphabetical order): with no public root in the
        # core, the yellow door is closed and says so.
        self.bot.handle_update(self.msg(1011, "/start"))
        self.transport.clear()
        self.bot.handle_update(self.cb(1011, "ref_no"))
        self.assertIn("ورودی عمومی باز نیست", self.transport.all_text())
        self.assertIsNone(self.bot.core.telegram_state(1011))

    def test_referral_yes_button_points_to_invite_link(self):
        self.bot.handle_update(self.msg(1012, "/start"))
        self.transport.clear()
        self.bot.handle_update(self.cb(1012, "ref_yes"))
        self.assertIn("لینک دعوتت", self.transport.all_text())
        self.assertIn("Start", self.transport.all_text())
        self.assertIsNone(self.bot.core.telegram_state(1012))

    def test_referral_no_registers_yellow_with_warning(self):
        pub = self.make_public_root()
        self.bot.handle_update(self.msg(1013, "/start"))
        self.transport.clear()
        self.bot.handle_update(self.cb(1013, "ref_no"))
        state = self.bot.core.telegram_state(1013)
        self.assertIsNotNone(state)
        user, links = state
        # Yellow zone: child of the public root, no real parent.
        self.assertEqual(user["segment"], "yellow")
        self.assertEqual(user["parent_id"], pub["id"])
        text = self.transport.all_text()
        # The same red warning green gets, plus the one honest line
        # about the separate public section.
        self.assertIn("🔴", text)
        self.assertIn("باطل می‌شه", text)
        self.assertIn("بخش عمومی", text)
        # The menu followed, and the issued subscription serves.
        self.assertTrue(self.button_datas())
        self.assertEqual(self.fetch_sub(links["subscription"]), 200)

    def test_walkin_user_has_full_menu_rights(self):
        self.make_public_root()
        self.bot.handle_update(self.msg(1014, "/start"))
        self.bot.handle_update(self.cb(1014, "ref_no"))
        walkin, links = self.bot.core.telegram_state(1014)
        self.assertEqual(walkin["segment"], "yellow")

        self.transport.clear()
        self.bot.handle_update(self.cb(1014, "sub"))
        # The walk-in's one link rides the assigned edge too —
        # yellow follows green's assignment (the seeded edge).
        self.assertIn(
            "http://edge1.example.invalid"
            f"/sub/{links['subscription']}",
            self.transport.all_text(),
        )
        self.transport.clear()
        self.bot.handle_update(self.cb(1014, "invite"))
        self.assertIn(
            f"https://t.me/{BOT_USERNAME}?start={links['invite']}",
            self.transport.all_text(),
        )

        # Resets work for yellow exactly as for green: the old door
        # dies, a new one is issued.
        old_token = links["subscription"]
        self.bot.handle_update(self.cb(1014, "reset_sub"))
        self.bot.handle_update(self.cb(1014, "reset_sub_yes"))
        _, new_links = self.bot.core.telegram_state(1014)
        self.assertNotEqual(new_links["subscription"], old_token)
        self.assertEqual(self.fetch_sub(old_token), 404)
        self.assertEqual(self.fetch_sub(new_links["subscription"]), 200)

        # And a yellow user's invitee is YELLOW too (owner's ruling,
        # 28 Dec 2026): the zone is inherited from the parent at any
        # depth — yellow is a full tree with parents and branches,
        # not a waiting room whose children escape into green.
        child, _ = self.register_via_bot(
            1015, new_links["invite"], "Yellow's Child"
        )
        self.assertEqual(child["segment"], "yellow")
        self.assertEqual(child["parent_id"], walkin["id"])

    def test_stranger_with_bad_invite_is_refused(self):
        self.bot.handle_update(self.msg(1002, "/start " + "0" * 32))
        self.assertIn("معتبر نیست", self.transport.all_text())
        self.assertIsNone(self.bot.core.telegram_state(1002))

    def test_invite_registration_binds_warns_and_shows_menu(self):
        root = self.make_root("Root BT3")
        user, links = self.register_via_bot(
            1003, root["links"]["invite"]
        )
        self.assertEqual(user["parent_id"], root["user"]["id"])
        self.assertEqual(user["telegram_id"], 1003)
        # The red warning went out at issuance...
        self.assertIn("باطل می‌شه", self.transport.all_text())
        self.assertIn("🔴", self.transport.all_text())
        # ...and a menu with the four buttons was shown.
        markups = [m["markup"] for m in self.transport.sent if m["markup"]]
        self.assertTrue(markups)
        datas = [
            btn["callback_data"]
            for kb in markups
            for row in kb["inline_keyboard"]
            for btn in row
            if "callback_data" in btn
        ]
        for expected in ("sub", "invite", "reset_sub", "reset_invite"):
            self.assertIn(expected, datas)

    def test_known_user_start_gets_menu_no_duplicate(self):
        root = self.make_root("Root BT4")
        user, _ = self.register_via_bot(1004, root["links"]["invite"])
        self.transport.clear()
        self.bot.handle_update(self.msg(1004, "/start"))
        again, _ = self.bot.core.telegram_state(1004)
        self.assertEqual(again["id"], user["id"])
        markups = [m["markup"] for m in self.transport.sent if m["markup"]]
        self.assertTrue(markups)  # a menu was sent

    def test_subscription_button_sends_my_url(self):
        root = self.make_root("Root BT5")
        _, links = self.register_via_bot(1005, root["links"]["invite"])
        self.transport.clear()
        self.bot.handle_update(self.cb(1005, "sub"))
        text = self.transport.all_text()
        # Exactly ONE link, spelled on the segment's assigned
        # (active) edge — the test core's seeded edge — never the
        # static canonical base and never a list (Amir's rule,
        # 29 Dec 2026).
        expected = (
            "http://edge1.example.invalid"
            f"/sub/{links['subscription']}"
        )
        self.assertIn(expected, text)
        self.assertEqual(text.count("/sub/"), 1)
        self.assertNotIn(f"{SUB_BASE}/sub/", text)
        self.assertNotIn("آدرس ۱", text)
        self.assertNotIn("آدرس ۲", text)

    def test_invite_button_sends_deep_link(self):
        root = self.make_root("Root BT6")
        _, links = self.register_via_bot(1006, root["links"]["invite"])
        self.transport.clear()
        self.bot.handle_update(self.cb(1006, "invite"))
        expected = (
            f"https://t.me/{BOT_USERNAME}?start={links['invite']}"
        )
        self.assertIn(expected, self.transport.all_text())

    def test_reset_subscription_flow_kills_old_link(self):
        root = self.make_root("Root BT7")
        _, links = self.register_via_bot(1007, root["links"]["invite"])
        old_token = links["subscription"]
        self.assertEqual(self.fetch_sub(old_token), 200)
        self.transport.clear()
        self.bot.handle_update(self.cb(1007, "reset_sub"))
        self.assertIn("می‌میره", self.transport.all_text())
        self.bot.handle_update(self.cb(1007, "reset_sub_yes"))
        _, new_links = self.bot.core.telegram_state(1007)
        new_token = new_links["subscription"]
        self.assertNotEqual(new_token, old_token)
        self.assertIn(
            f"{SUB_BASE}/sub/{new_token}", self.transport.all_text()
        )
        self.assertEqual(self.fetch_sub(old_token), 404)
        self.assertEqual(self.fetch_sub(new_token), 200)

    def test_reset_invite_flow_keeps_tree(self):
        root = self.make_root("Root BT8")
        parent, parent_links = self.register_via_bot(
            1008, root["links"]["invite"], "Parent"
        )
        child, _ = self.register_via_bot(
            1009, parent_links["invite"], "Child"
        )
        self.assertEqual(child["parent_id"], parent["id"])
        old_invite = parent_links["invite"]

        self.bot.handle_update(self.cb(1008, "reset_invite"))
        self.bot.handle_update(self.cb(1008, "reset_invite_yes"))
        _, new_links = self.bot.core.telegram_state(1008)
        self.assertNotEqual(new_links["invite"], old_invite)

        # The old invite is dead for new registrations...
        code, _ = self.raw(
            "POST",
            "/register",
            {"invite_token": old_invite, "display_name": "Latecomer"},
        )
        self.assertEqual(code, 400)
        # ...the existing child kept its parent (the tree did not move)...
        code, got = self.raw("GET", f"/users/{child['id']}")
        self.assertEqual(got["user"]["parent_id"], parent["id"])
        # ...and the new invite registers children under the same parent.
        code, obj = self.raw(
            "POST",
            "/register",
            {
                "invite_token": new_links["invite"],
                "display_name": "Child 2",
            },
        )
        self.assertEqual(code, 201, obj)
        self.assertEqual(obj["user"]["parent_id"], parent["id"])

    def test_reset_cooldown_surfaces_in_persian(self):
        root = self.make_root("Root BT9")
        _, links = self.register_via_bot(1009 + 100, root["links"]["invite"])
        tid = 1109
        self.bot.handle_update(self.cb(tid, "reset_sub"))
        self.bot.handle_update(self.cb(tid, "reset_sub_yes"))
        _, after_first = self.bot.core.telegram_state(tid)
        self.assertNotEqual(
            after_first["subscription"], links["subscription"]
        )
        self.transport.clear()
        # Immediately again: the core's cooldown must surface, in
        # Persian, and no new token may be issued.
        self.bot.handle_update(self.cb(tid, "reset_sub"))
        self.bot.handle_update(self.cb(tid, "reset_sub_yes"))
        self.assertIn("کول‌داون", self.transport.all_text())
        _, after_second = self.bot.core.telegram_state(tid)
        self.assertEqual(
            after_second["subscription"], after_first["subscription"]
        )

    def test_non_admin_cannot_mint_root(self):
        root = self.make_root("Root BT10")
        self.register_via_bot(1010, root["links"]["invite"])
        before = self.root_created_count()
        self.transport.clear()
        self.bot.handle_update(self.msg(1010, "/root"))
        self.bot.handle_update(self.msg(1010, "Sneaky Root"))
        self.assertEqual(self.root_created_count(), before)
        self.assertNotIn("/sub/", self.transport.all_text())

    def test_admin_mints_root_and_receives_both_links(self):
        before = self.root_created_count()
        self.bot.handle_update(self.msg(ADMIN_TID, "/root"))
        self.assertIn("نام ریشه", self.transport.all_text())
        self.transport.clear()
        self.bot.handle_update(self.msg(ADMIN_TID, "Root Via Bot"))
        text = self.transport.all_text()
        self.assertIn("ساخته شد", text)
        self.assertEqual(self.root_created_count(), before + 1)
        # Both links were handed over, and the subscription one works.
        sub_line = [
            line for line in text.splitlines() if "/sub/" in line
        ]
        self.assertTrue(sub_line)
        token = sub_line[0].rsplit("/", 1)[-1].strip()
        self.assertEqual(self.fetch_sub(token), 200)
        self.assertIn(
            f"https://t.me/{BOT_USERNAME}?start=", text
        )

    # -- stage 9: in-chat fresh-config delivery ----------------------
    # The subscription update travels the edge address it hangs
    # off; when that edge dies for a user, the update dies too.
    # The «دریافت کانفیگ تازه» button is the second road: the core's
    # current render, delivered inside the chat, plus the ONE
    # subscription link spelled on the active edge (Amir's rule,
    # 29 Dec 2026 — a standby edge is never spelled to a user).

    def fetch_bundle_lines(self, token):
        import base64

        req = urllib.request.Request(self.base + f"/sub/{token}")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return (
                base64.b64decode(resp.read().decode())
                .decode()
                .splitlines()
            )

    def test_menu_carries_fresh_configs_button(self):
        root = self.make_root("Root SD0")
        self.register_via_bot(3001, root["links"]["invite"])
        self.assertIn("fresh", self.button_datas())

    def test_fresh_configs_delivers_current_render_and_edge_url(self):
        root = self.make_root("Root SD1")
        _, links = self.register_via_bot(3002, root["links"]["invite"])
        self.transport.clear()
        self.bot.handle_update(self.cb(3002, "fresh"))
        text = self.transport.all_text()
        # Every config line the core currently serves for this user
        # arrived in the chat, unchanged.
        for line in self.fetch_bundle_lines(links["subscription"]):
            self.assertIn(line, text)
        # And the subscription URL spelled on the live edge's own
        # address — the test core's seeded edge — same token.
        self.assertIn(
            "http://edge1.example.invalid"
            f"/sub/{links['subscription']}",
            text,
        )
        # Exactly one subscription link in the whole delivery —
        # no numbered addresses, no second spelling.
        self.assertEqual(text.count("/sub/"), 1)
        self.assertNotIn("آدرس ۱", text)
        self.assertNotIn("آدرس ۲", text)

    def test_fresh_configs_spells_only_the_active_edge(self):
        root = self.make_root("Root SD2")
        _, links = self.register_via_bot(3003, root["links"]["invite"])
        code, edge = self.raw("POST", "/admin/edges", {
            "name": "edge-two", "host": "edge2.example.invalid",
            "vless_port": 443, "hysteria2_port": 443,
            "tuic_port": 8443, "segment": "green", "role": "standby"})
        self.assertIn(code, (200, 201), edge)
        self.transport.clear()
        self.bot.handle_update(self.cb(3003, "fresh"))
        text = self.transport.all_text()
        token = links["subscription"]
        # The active edge's spelling arrives; the standby's never
        # does (Amir's rule, 29 Dec 2026).
        self.assertIn(f"http://edge1.example.invalid/sub/{token}", text)
        self.assertNotIn("edge2.example.invalid", text)
        self.assertEqual(text.count("/sub/"), 1)

    def test_fresh_configs_refused_for_stranger(self):
        self.bot.handle_update(self.msg(3004, "/start"))
        self.transport.clear()
        self.bot.handle_update(self.cb(3004, "fresh"))
        text = self.transport.all_text()
        # Nothing for the unbound: the front-door question again,
        # and no config of anyone's leaks into the chat.
        self.assertIn("از طرف کسی معرفی شدی؟", text)
        self.assertNotIn("vless://", text)
        self.assertNotIn("/sub/", text)
        self.assertIsNone(self.bot.core.telegram_state(3004))

    # -- the eye-token button is REMOVED (Amir's order, 29 Dec 2026) --
    # The bot once handed the eye's shared token to any registered
    # user in one tap. Amir ordered the flow out of the bot: no
    # button, no handler. The core's eye-token endpoint still
    # exists, but nothing in the bot reaches it — a stale
    # «eye_token» callback from an old cached keyboard resolves
    # to nothing but the menu, for bound and stranger alike.

    def test_menu_has_no_eye_token_button(self):
        root = self.make_root("Root ET0")
        self.register_via_bot(3101, root["links"]["invite"])
        self.assertNotIn("eye_token", self.button_datas())

    def test_eye_token_callback_no_longer_resolves(self):
        root = self.make_root("Root ET1")
        self.register_via_bot(3102, root["links"]["invite"])
        self.transport.clear()
        self.bot.handle_update(self.cb(3102, "eye_token"))
        text = self.transport.all_text()
        # The stale callback falls through to the menu; the token
        # the core holds is never spoken by the bot.
        self.assertNotIn(EYE_TOKEN_VALUE, text)
        self.assertNotIn("توکن اپ چشم", text)
        markups = [m for m in self.transport.sent if m["markup"]]
        self.assertTrue(markups)  # the menu came back

    def test_eye_token_refused_for_stranger(self):
        self.bot.handle_update(self.msg(3103, "/start"))
        self.transport.clear()
        self.bot.handle_update(self.cb(3103, "eye_token"))
        text = self.transport.all_text()
        self.assertIn("از طرف کسی معرفی شدی؟", text)
        self.assertNotIn(EYE_TOKEN_VALUE, text)
        self.assertIsNone(self.bot.core.telegram_state(3103))

    # -- the official channel introduction ----------------------------

    def channel_blocks(self):
        return [
            m for m in self.transport.sent
            if m["text"] == j4m_bot.CHANNEL_TEXT
        ]

    def test_invite_registration_introduces_the_channel(self):
        root = self.make_root("Root CH1")
        self.register_via_bot(2001, root["links"]["invite"])
        blocks = self.channel_blocks()
        self.assertEqual(len(blocks), 1)
        self.assertIn("کانال رسمی", blocks[0]["text"])
        self.assertIn("نسخه‌های جعلی", blocks[0]["text"])
        joins = [
            b for b in self.url_buttons()
            if b["url"] == "https://t.me/j4mProtocol"
            and b["text"] == "عضویت در کانال"
        ]
        self.assertTrue(joins)

    def test_walkin_registration_introduces_the_channel(self):
        self.make_public_root()
        self.bot.handle_update(self.msg(2002, "/start"))
        self.transport.clear()
        self.bot.handle_update(self.cb(2002, "ref_no"))
        self.assertIsNotNone(self.bot.core.telegram_state(2002))
        self.assertEqual(len(self.channel_blocks()), 1)
        self.assertIn(
            "https://t.me/j4mProtocol",
            [b["url"] for b in self.url_buttons()],
        )

    def test_returning_user_start_introduces_the_channel_once(self):
        root = self.make_root("Root CH3")
        self.register_via_bot(2003, root["links"]["invite"])
        self.transport.clear()
        self.bot.handle_update(self.msg(2003, "/start"))
        # Exactly one channel block in this /start response…
        self.assertEqual(len(self.channel_blocks()), 1)
        # …and the menu still followed it.
        self.assertIn("sub", self.button_datas())

    def test_menu_carries_the_channel_button(self):
        root = self.make_root("Root CH4")
        self.register_via_bot(2004, root["links"]["invite"])
        menu_buttons = [
            b for b in self.url_buttons()
            if b["text"] == "📢 کانال رسمی J4M"
        ]
        self.assertTrue(menu_buttons)
        self.assertEqual(
            menu_buttons[0]["url"], "https://t.me/j4mProtocol")


if __name__ == "__main__":
    unittest.main()
