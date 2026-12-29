#!/usr/bin/env python3
"""J4M Telegram bot — the only issuance surface (design §۴.۶).

The bot mints nothing on its own. It holds no state and never touches
a database: every read and every mutation goes through the core's
internal API, authenticated with the bot's own core credential
(J4M_CORE_BOT_TOKEN on the core side). The single-writer law holds —
the core is the only writer; the bot is a remote control with a
Persian face.

Issuance law (from the design, not negotiable in code):
  * Two doors, two zones (stage 6.5, design §۴.۱۳). The GREEN door
    is a live invite deep link (t.me/<bot>?start=<invite_token>):
    the new user becomes the invite owner's child in the tree,
    where everyone has a parent and everyone is identifiable. The
    YELLOW door is the bot's public address itself: a stranger with
    no invite is asked «از طرف کسی معرفی شدی؟» ("were you referred
    by someone?") — "yes" points them back to their invite link;
    "no" registers them as a walk-in under the public root, in the
    isolated yellow segment: same links and rights inside their
    zone, but treated as potentially dangerous and first to burn.
  * One Telegram account binds to exactly one user (the core enforces
    it; the bot just shows the result).
  * Every user has exactly two permanent links — subscription and
    invite — and the bot hands out those. One delivery exception
    (stage 9, sub-delivery fix): the «دریافت کانفیگ تازه» button
    hands the user the CURRENT rendered links of their own live
    subscription, inside the chat — the same credentials the
    subscription itself serves at that minute, minted nowhere and
    new in no way. It exists because a subscription update travels
    the edge address it hangs off; when that edge dies for the
    user, the update dies with it, and the chat is the one road
    an edge outage cannot close. The same spirit carries the eye
    token (stage 9, public eye release): the published eye app
    holds no token, so a registered user fetches it here — one tap
    on «توکن اپ چشم» — and pastes it into the app once. Strangers
    get nothing; the core re-checks the binding before answering.
  * At issuance the bot shows the red anti-sharing warning: the
    config is for one person's own devices, under a simultaneous-use
    ceiling; breaching the ceiling revokes that config. Sharing the
    INVITE link is unlimited and never punished.
  * Every entrant is introduced to the official channel
    (https://t.me/j4mProtocol): the registration success and a
    returning user's /start carry a short block with a join
    button, and the main menu keeps a channel button — so nobody
    loses the one place news and fake-version warnings live. An
    introduction, never a gate: there is no join check anywhere.
  * Resets (subscription and invite) ask for confirmation, call the
    core (which enforces the cooldown and logs the event), and the
    cooldown is surfaced to the user in Persian.
  * Roots are minted only by an admin (J4M_BOT_ADMIN_IDS) through
    /root. For everyone else the command does not exist.

Anti-sharing ceiling — honest scope note: what lives here today is
the warning at issuance plus the revocation plumbing (the resets and
the core's revoke paths). Live per-user connection counting needs
engine statistics and lands with the panel/stats work in stage 7;
nothing in this file pretends to count connections.

Standard library only: Telegram is spoken over HTTPS long polling
with urllib — no webhook, no third-party packages.

Environment:
    J4M_BOT_TOKEN       Telegram bot token from BotFather. If empty,
                        the bot logs a clear "waiting for token"
                        message and exits — the staged state until
                        the owner fills it in (with vi, in bot.env).
    J4M_BOT_USERNAME    the bot's @username, for invite deep links
    J4M_BOT_ADMIN_IDS   comma-separated Telegram IDs allowed to mint
                        roots with /root (Amir only)
    J4M_CORE_URL        core base URL, e.g. http://127.0.0.1:8787
    J4M_CORE_TOKEN      the bot's own credential for the core API
    J4M_PUBLIC_SUB_BASE public base the subscription links hang off,
                        e.g. https://sub.example.invalid — the user-
                        facing URL is {base}/sub/{token}
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request

# ---------------------------------------------------------------------
# Persian texts. Firm where the design is firm (the warning), warm
# everywhere else.
# ---------------------------------------------------------------------

WARNING_TEXT = (
    "🔴 هشدار مهم — این کانفیگ فقط برای خودته\n"
    "📱 سقف مصرف هم‌زمان = دستگاه‌های خودت (گوشی، لپ‌تاپ، گوشی دوم)\n"
    "⛔ کانفیگ رو به کسی بدی و سقف رد بشه، کانفیگت باطل می‌شه\n"
    "💌 می‌خوای به کسی دسترسی بدی؟ لینک دعوتت رو بفرست — "
    "پخشش آزاد و نامحدوده"
)

QUESTION_TEXT = "سلام! 👋\nبه J4M خوش آمدی 🌿\nاز طرف کسی معرفی شدی؟"

REFERRAL_YES_TEXT = (
    "🔗 لینک دعوتت رو باز کن و Start رو بزن\n"
    "✅ ثبت‌نامت خودکار انجام می‌شه\n"
    "📌 لینک رو گم کردی؟ از معرفی‌کننده‌ت بخواه دوباره بفرسته"
)

# The yellow warning is the green warning, word for word, plus one
# honest line: public walk-ins sit in a separate section. They are
# told so to their face — no quiet second-class treatment.
YELLOW_EXTRA_LINE = (
    "🟡 یه نکته شفاف: چون بدون دعوت اومدی، حسابت تو بخش عمومی و "
    "جدا از بقیه‌ست"
)

WALKIN_CLOSED_TEXT = (
    "الان ورودی عمومی باز نیست. اگر لینک دعوت داری، همان را باز "
    "کن؛ اگر نداری، از یکی از کاربرهای J4M بخواه لینک دعوتش را "
    "برایت بفرستد."
)

BAD_INVITE_TEXT = (
    "❌ این لینک دعوت معتبر نیست\n"
    "یا اشتباه کپی شده، یا صاحبش ریستش کرده\n"
    "💌 از دعوت‌کننده‌ت بخواه لینک تازه‌ش رو بفرسته"
)

WELCOME_TEXT = "خوش آمدی! 🌿\n✅ کانفیگت ساخته شد\n👇 منوی تو:"

MENU_TEXT = "👇 منوی تو:"

# The in-chat delivery (stage 9, sub-delivery fix): the user's own
# current configs, handed over inside this chat. A subscription URL
# hangs off one edge's address and its update travels that same
# address — when the edge dies for the user, the update dies too.
# Telegram is a road no edge outage closes.
FRESH_TEXT = (
    "📥 کانفیگ تازه‌ت — با آدرس فعال فعلی ساخته شده\n"
    "👇 هر لینک رو کپی کن و توی اپت وارد کن:"
)

FRESH_FAILED_TEXT = (
    "❌ الان کانفیگ تازه ساخته نشد\n"
    "کمی بعد دوباره تلاش کن"
)

# The eye token handout (stage 9, public eye release): the public
# eye app ships with no token inside it — a token printed in a
# published APK would be a published token. Its owner, a registered
# user, fetches the token here in one tap and pastes it into the
# app once; the app keeps it on the phone from then on. The token
# rides in its own message so Telegram's copy affordance is one tap
# on exactly the credential and nothing else.
EYE_TOKEN_GUIDE_TEXT = (
    "👁 توکن اپ چشم\n"
    "📌 این توکن رو کپی کن و توی اپ «بررسی اتصال» بچسبون — "
    "فقط یه بار لازمه، اپ نگهش می‌داره\n"
    "🤫 این توکن مال کاربرای J4Mـه؛ منتشرش نکن"
)

EYE_TOKEN_FAILED_TEXT = (
    "❌ الان توکن اپ چشم در دسترس نیست\n"
    "کمی بعد دوباره تلاش کن"
)

# The official channel (Amir's ruling, 29 Dec 2026): every entrant
# is introduced to it — news, fake-version warnings and notices
# live there and nowhere else, exactly what the channel itself
# posts about. An introduction, never a gate: no join check, no
# locked feature; the user is simply shown the door.
CHANNEL_URL = "https://t.me/j4mProtocol"

CHANNEL_TEXT = (
    "📢 کانال رسمی J4M\n"
    "📰 خبرها، هشدار نسخه‌های جعلی و اطلاعیه‌ها فقط اینجاست\n"
    "✅ برای اینکه از قافله جا نمونی، عضو شو"
)

ASK_RESET_SUB_TEXT = (
    "🔄 ریست کانفیگ\n"
    "⚠️ لینک فعلیت همین حالا می‌میره\n"
    "📵 دستگاه‌های وصل قطع می‌شن و باید لینک تازه رو وارد کنی\n"
    "مطمئنی؟"
)

ASK_RESET_INVITE_TEXT = (
    "🔄 ریست لینک دعوت\n"
    "⚠️ لینک دعوت فعلیت می‌میره و یه تازه می‌گیری\n"
    "🌳 خیالت راحت: درختت و دعوت‌شده‌هات سر جاشونن، "
    "فقط درِ دعوت عوض می‌شه\n"
    "مطمئنی؟"
)

CANCELLED_TEXT = "لغو شد. ✅"

ROOT_ASK_NAME_TEXT = "نام ریشهٔ تازه را بفرست:"

_FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹"


def fa_num(n):
    return "".join(_FA_DIGITS[int(d)] if d.isdigit() else d for d in str(n))


def fa_duration(seconds):
    seconds = int(seconds)
    if seconds >= 3600:
        h, rem = divmod(seconds, 3600)
        m = rem // 60
        if m:
            return f"{fa_num(h)} ساعت و {fa_num(m)} دقیقه"
        return f"{fa_num(h)} ساعت"
    if seconds >= 60:
        return f"{fa_num(seconds // 60)} دقیقه"
    return f"{fa_num(seconds)} ثانیه"


def cooldown_text(retry_after):
    return (
        "⏳ هنوز زوده — ریست لینک کول‌داون داره\n"
        f"🕐 {fa_duration(retry_after)} دیگه دوباره تلاش کن"
    )


def question_keyboard():
    return {
        "inline_keyboard": [
            [
                {
                    "text": "✅ بله، لینک دعوت دارم",
                    "callback_data": "ref_yes",
                }
            ],
            [
                {
                    "text": "🚶 نه، همین‌طوری اومدم",
                    "callback_data": "ref_no",
                }
            ],
        ]
    }


def menu_keyboard():
    return {
        "inline_keyboard": [
            [{"text": "🔗 کانفیگ من", "callback_data": "sub"}],
            [{"text": "📥 دریافت کانفیگ تازه", "callback_data": "fresh"}],
            [{"text": "👁 توکن اپ چشم", "callback_data": "eye_token"}],
            [{"text": "💌 لینک دعوت من", "callback_data": "invite"}],
            [{"text": "🔄 ریست کانفیگ", "callback_data": "reset_sub"}],
            [
                {
                    "text": "🔄 ریست لینک دعوت",
                    "callback_data": "reset_invite",
                }
            ],
            [{"text": "📢 کانال رسمی J4M", "url": CHANNEL_URL}],
        ]
    }


def channel_keyboard():
    return {
        "inline_keyboard": [
            [{"text": "عضویت در کانال", "url": CHANNEL_URL}]
        ]
    }


def confirm_keyboard(action):
    return {
        "inline_keyboard": [
            [
                {"text": "بله، ریست کن", "callback_data": f"{action}_yes"},
                {"text": "انصراف", "callback_data": "menu"},
            ]
        ]
    }


# ---------------------------------------------------------------------
# Core client — the bot's only door to state.
# ---------------------------------------------------------------------


class CoreClient:
    def __init__(self, base_url, token):
        self.base = base_url.rstrip("/")
        self.token = token

    def _call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read())
            except Exception:
                return e.code, {"error": "core error"}
        except urllib.error.URLError:
            return 0, {"error": "core unreachable"}

    def telegram_state(self, telegram_id):
        """(user, links) for a bound account, or None."""
        code, obj = self._call("GET", f"/telegram/users/{telegram_id}")
        if code == 200:
            return obj["user"], obj["links"]
        return None

    def telegram_delivery(self, telegram_id):
        """The in-chat delivery payload for a bound account — the
        user's current rendered configs, their subscription token
        and the segment's assigned (active) edge — or None."""
        code, obj = self._call(
            "GET", f"/telegram/users/{telegram_id}/delivery"
        )
        if code == 200:
            return obj
        return None

    def telegram_eye_token(self, telegram_id):
        """The Iran eye's shared token for a bound account, or
        None — the core answers 404 for an unbound account and
        this client flattens every non-200 to None, so a stranger
        and a core hiccup look the same to the caller and neither
        leaks anything."""
        code, obj = self._call(
            "GET", f"/telegram/users/{telegram_id}/eye-token"
        )
        if code == 200:
            return obj.get("eye_token")
        return None

    def telegram_register(self, invite_token, telegram_id, display_name):
        return self._call(
            "POST",
            "/telegram/register",
            {
                "invite_token": invite_token,
                "telegram_id": telegram_id,
                "display_name": display_name,
            },
        )

    def telegram_register_walkin(self, telegram_id, display_name):
        return self._call(
            "POST",
            "/telegram/register-walkin",
            {
                "telegram_id": telegram_id,
                "display_name": display_name,
            },
        )

    def reset_subscription(self, user_id):
        return self._call(
            "POST", "/subscriptions/reset", {"user_id": user_id}
        )

    def reset_invite(self, user_id):
        return self._call("POST", "/invites/reset", {"user_id": user_id})

    def create_root(self, display_name):
        return self._call(
            "POST", "/admin/roots", {"display_name": display_name}
        )


# ---------------------------------------------------------------------
# Telegram transport — real one over urllib. Tests substitute a fake
# with the same two methods the bot uses.
# ---------------------------------------------------------------------


class TelegramTransport:
    def __init__(self, token):
        self.api = f"https://api.telegram.org/bot{token}/"

    def _call(self, method, payload):
        data = json.dumps(payload).encode()
        req = urllib.request.Request(self.api + method, data=data)
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=40) as resp:
            out = json.loads(resp.read())
        if not out.get("ok"):
            raise RuntimeError(f"telegram {method} failed: {out}")
        return out["result"]

    def get_updates(self, offset, timeout=30):
        return self._call(
            "getUpdates",
            {"offset": offset, "timeout": timeout,
             "allowed_updates": ["message", "callback_query"]},
        )

    def send_message(self, chat_id, text, reply_markup=None):
        payload = {"chat_id": chat_id, "text": text}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return self._call("sendMessage", payload)

    def answer_callback(self, callback_id, text=None):
        payload = {"callback_query_id": callback_id}
        if text:
            payload["text"] = text
        return self._call("answerCallbackQuery", payload)


# ---------------------------------------------------------------------
# The bot logic. Transport- and core-agnostic: handle_update() is the
# single entry point, which is what the tests drive.
# ---------------------------------------------------------------------


class Bot:
    def __init__(self, core, transport, username="", admin_ids=(),
                 sub_base=""):
        self.core = core
        self.tg = transport
        self.username = (username or "").lstrip("@")
        self.admin_ids = {int(a) for a in admin_ids}
        self.sub_base = (sub_base or "").rstrip("/")
        # chat_id -> True while we wait for a root name from an admin.
        self._pending_root_name = {}

    # -- link builders -------------------------------------------------
    def subscription_url(self, token):
        if self.sub_base:
            return f"{self.sub_base}/sub/{token}"
        return token

    def edge_subscription_url(self, host, token):
        """The subscription spelled on one edge's own address:
        every edge fronts /sub/ on its port 80, so the URL is
        that host plus the token path. Used for the segment's
        assigned (active) edge — the one host a user ever sees
        (Amir's rule, 29 Dec 2026)."""
        if "://" in host:
            return f"{host}/sub/{token}"
        return f"http://{host}/sub/{token}"

    def invite_link(self, token):
        if self.username:
            return f"https://t.me/{self.username}?start={token}"
        return token

    # -- helpers --------------------------------------------------------
    def _send_menu(self, chat_id):
        self.tg.send_message(chat_id, MENU_TEXT, menu_keyboard())

    def _send_channel_intro(self, chat_id):
        # The channel introduction: a short block and a join
        # button. Sent once per arrival — at registration and on a
        # returning user's /start — never as a gate.
        self.tg.send_message(chat_id, CHANNEL_TEXT, channel_keyboard())

    def _send_question(self, chat_id):
        # The front-door question (stage 6.5): referred, or walk-in?
        self.tg.send_message(chat_id, QUESTION_TEXT, question_keyboard())

    def _state(self, telegram_id):
        return self.core.telegram_state(telegram_id)

    @staticmethod
    def _display_name(from_user):
        first = (from_user.get("first_name") or "").strip()
        last = (from_user.get("last_name") or "").strip()
        name = f"{first} {last}".strip()
        if name:
            return name
        if from_user.get("username"):
            return "@" + from_user["username"]
        return "کاربر تلگرام"

    # -- update dispatch --------------------------------------------------
    def handle_update(self, update):
        if "callback_query" in update:
            self._handle_callback(update["callback_query"])
        elif "message" in update:
            self._handle_message(update["message"])

    # -- messages ---------------------------------------------------------
    def _handle_message(self, message):
        chat_id = message["chat"]["id"]
        from_user = message.get("from") or {}
        telegram_id = from_user.get("id")
        text = (message.get("text") or "").strip()
        if telegram_id is None:
            return

        # A pending admin conversation eats the next message as the
        # root's name — before any command parsing.
        if self._pending_root_name.pop(chat_id, False):
            if text and not text.startswith("/"):
                return self._mint_root(chat_id, text)
            # A command instead of a name: fall through and handle it.

        if text == "/start" or text.startswith("/start "):
            payload = text[len("/start"):].strip() or None
            return self._start(chat_id, telegram_id, from_user, payload)

        if text == "/root" and telegram_id in self.admin_ids:
            self._pending_root_name[chat_id] = True
            return self.tg.send_message(chat_id, ROOT_ASK_NAME_TEXT)

        # Anything else: known users get the menu, strangers get the
        # front-door question. (/root from a non-admin lands here too
        # — for them the command simply does not exist.)
        if self._state(telegram_id) is not None:
            return self._send_menu(chat_id)
        return self._send_question(chat_id)

    def _start(self, chat_id, telegram_id, from_user, payload):
        # Log who knocked — the owner reads his own Telegram ID from
        # this line after first contact, to fill J4M_BOT_ADMIN_IDS.
        # (The payload is a credential; it is never logged.)
        log(
            f"/start telegram_id={telegram_id} "
            f"payload={'yes' if payload else 'no'}"
        )
        state = self._state(telegram_id)
        if state is not None:
            # Already bound: the channel introduction rides along
            # once, then the menu, whatever the payload says.
            self._send_channel_intro(chat_id)
            return self._send_menu(chat_id)
        if not payload:
            # No invite in hand: ask the question (stage 6.5). The
            # two buttons below the question are the two doors.
            return self._send_question(chat_id)
        code, obj = self.core.telegram_register(
            payload, telegram_id, self._display_name(from_user)
        )
        if code == 201:
            self.tg.send_message(chat_id, WARNING_TEXT)
            self.tg.send_message(chat_id, WELCOME_TEXT)
            self._send_channel_intro(chat_id)
            return self._send_menu(chat_id)
        if code == 409:
            # Bound between our state check and the register call.
            return self._send_menu(chat_id)
        return self.tg.send_message(chat_id, BAD_INVITE_TEXT)

    def _register_walkin(self, chat_id, telegram_id, from_user):
        """The yellow door (stage 6.5): the stranger tapped «نه،
        همین‌طوری اومدم» — register them under the public root, in
        the yellow segment, with the same warning plus the one
        honest line about the separate section."""
        code, obj = self.core.telegram_register_walkin(
            telegram_id, self._display_name(from_user)
        )
        if code == 201:
            self.tg.send_message(
                chat_id, WARNING_TEXT + "\n\n" + YELLOW_EXTRA_LINE
            )
            self.tg.send_message(chat_id, WELCOME_TEXT)
            self._send_channel_intro(chat_id)
            return self._send_menu(chat_id)
        if code == 409:
            # Bound between the question and the tap.
            return self._send_menu(chat_id)
        # No public root yet (503) or the core is unreachable: the
        # public door is closed right now — say so plainly.
        return self.tg.send_message(chat_id, WALKIN_CLOSED_TEXT)

    def _mint_root(self, chat_id, name):
        code, obj = self.core.create_root(name)
        if code != 201:
            return self.tg.send_message(
                chat_id, "ساخت ریشه ناموفق بود؛ هسته خطا داد."
            )
        links = obj["links"]
        text = (
            f"✅ ریشهٔ «{name}» ساخته شد.\n\n"
            "کانفیگ:\n"
            f"{self.subscription_url(links['subscription'])}\n\n"
            "لینک دعوت:\n"
            f"{self.invite_link(links['invite'])}\n\n"
            "هر دو را دستی به صاحبش برسان."
        )
        return self.tg.send_message(chat_id, text)

    def _active_subscription_url(self, telegram_id, token):
        """The ONE subscription URL a user ever receives (Amir's
        rule, 29 Dec 2026): spelled on the segment's assigned
        (active) edge, derived at tap time from the core's
        delivery payload — never a list, never a standby. A
        tap-time derivation cannot go stale: the old static
        public base (J4M_PUBLIC_SUB_BASE) kept handing out
        zurich-1's address after that edge was decommissioned
        (proven live, 29 Dec 2026), and the every-live-edge
        spelling that replaced it for a few hours was rejected
        the same night. The canonical base remains only as the
        fallback for a moment with no assigned edge at all."""
        delivery = self.core.telegram_delivery(telegram_id)
        edges = (delivery or {}).get("edges") or []
        if edges:
            return self.edge_subscription_url(edges[0]["host"], token)
        return self.subscription_url(token)

    def _send_my_config(self, chat_id, telegram_id, links):
        """«کانفیگ من»: exactly one subscription link — the
        active edge's spelling of the user's live token."""
        return self.tg.send_message(
            chat_id,
            "🔗 کانفیگ تو (فقط برای خودت):\n"
            + self._active_subscription_url(
                telegram_id, links["subscription"]
            ),
        )

    def _send_fresh_configs(self, chat_id, telegram_id):
        """The second delivery road (stage 9, sub-delivery fix):
        the user's CURRENT configs, delivered inside this chat.
        Telegram reaches the user even when an edge does not, so an
        edge outage can no longer starve the very update that would
        heal it. The core renders at tap time against the current
        edge assignment; nothing is minted, reset or rotated here —
        the same live subscription, carried by hand. The follow-up
        message carries the ONE subscription link, spelled on the
        active edge — the same single link «کانفیگ من» gives."""
        delivery = self.core.telegram_delivery(telegram_id)
        if delivery is None or not delivery.get("configs"):
            return self.tg.send_message(chat_id, FRESH_FAILED_TEXT)
        self.tg.send_message(
            chat_id,
            FRESH_TEXT + "\n\n" + "\n\n".join(delivery["configs"]),
        )
        return self.tg.send_message(
            chat_id,
            "🔗 کانفیگ تو (فقط برای خودت):\n"
            + self._active_subscription_url(
                telegram_id, delivery["subscription"]
            ),
        )

    def _send_eye_token(self, chat_id, telegram_id):
        """The eye token handout (stage 9, public eye release):
        one tap in the menu, the token in the chat. The guidance
        rides first, the token follows alone in its own message —
        one tap copies exactly the credential. Only bound users
        reach this handler at all (the callback dispatcher sends
        strangers back to the front-door question), and the core
        re-checks the binding on its side before answering."""
        token = self.core.telegram_eye_token(telegram_id)
        if not token:
            return self.tg.send_message(chat_id, EYE_TOKEN_FAILED_TEXT)
        self.tg.send_message(chat_id, EYE_TOKEN_GUIDE_TEXT)
        return self.tg.send_message(chat_id, token)

    # -- callbacks ---------------------------------------------------------
    def _handle_callback(self, query):
        self.tg.answer_callback(query["id"])
        chat_id = query["message"]["chat"]["id"]
        from_user = query.get("from") or {}
        telegram_id = from_user.get("id")
        data = query.get("data") or ""
        if telegram_id is None:
            return
        state = self._state(telegram_id)
        if state is None:
            # Unbound: the only buttons that mean anything are the
            # two doors under the front-door question (stage 6.5).
            if data == "ref_yes":
                return self.tg.send_message(chat_id, REFERRAL_YES_TEXT)
            if data == "ref_no":
                return self._register_walkin(
                    chat_id, telegram_id, from_user
                )
            return self._send_question(chat_id)
        user, links = state
        user_id = user["id"]

        if data == "menu":
            return self._send_menu(chat_id)
        if data == "sub":
            return self._send_my_config(chat_id, telegram_id, links)
        if data == "fresh":
            return self._send_fresh_configs(chat_id, telegram_id)
        if data == "eye_token":
            return self._send_eye_token(chat_id, telegram_id)
        if data == "invite":
            return self.tg.send_message(
                chat_id,
                "💌 لینک دعوت تو — پخشش آزاد و نامحدوده:\n"
                + self.invite_link(links["invite"]),
            )
        if data == "reset_sub":
            return self.tg.send_message(
                chat_id, ASK_RESET_SUB_TEXT,
                confirm_keyboard("reset_sub"),
            )
        if data == "reset_invite":
            return self.tg.send_message(
                chat_id, ASK_RESET_INVITE_TEXT,
                confirm_keyboard("reset_invite"),
            )
        if data == "reset_sub_yes":
            return self._do_reset(
                chat_id, self.core.reset_subscription, user_id, "sub"
            )
        if data == "reset_invite_yes":
            return self._do_reset(
                chat_id, self.core.reset_invite, user_id, "invite"
            )
        return self._send_menu(chat_id)

    def _do_reset(self, chat_id, reset_fn, user_id, kind):
        code, obj = reset_fn(user_id)
        if code == 429:
            return self.tg.send_message(
                chat_id, cooldown_text(obj.get("retry_after_seconds", 0))
            )
        if code != 200:
            return self.tg.send_message(
                chat_id, "ریست ناموفق بود؛ کمی بعد دوباره تلاش کن."
            )
        if kind == "sub":
            text = (
                "✅ کانفیگ تازه‌ت آماده‌ست:\n"
                + self.subscription_url(obj["subscription"])
                + "\n🗑 لینک قبلی باطل شد"
            )
        else:
            text = (
                "✅ لینک دعوت تازه‌ت آماده‌ست:\n"
                + self.invite_link(obj["invite"])
                + "\n🗑 لینک قبلی باطل شد"
            )
        self.tg.send_message(chat_id, text)
        return self._send_menu(chat_id)


# ---------------------------------------------------------------------
# Entry point: long polling. No webhook — the bot reaches out, so it
# works from behind the droplet's firewall with zero inbound ports.
# ---------------------------------------------------------------------


def log(msg):
    """INFO-level log line (stdout; the deployment redirects it to the
    bot's log file). Every /start is logged with the sender's
    telegram_id — that is how the owner learns his own ID for
    J4M_BOT_ADMIN_IDS, straight from the log, no third-party ID bot."""
    print(f"[j4m-bot] {msg}", flush=True)


def main():
    token = os.environ.get("J4M_BOT_TOKEN", "").strip()
    if not token:
        # Staged state, not an error: the deployment is wired and
        # waiting for the owner to fill the token into bot.env.
        log(
            "J4M_BOT_TOKEN is empty — waiting for token. "
            "Fill J4M_BOT_TOKEN in bot.env (with vi) and start again; "
            "bot not started."
        )
        return 0
    core_url = os.environ.get("J4M_CORE_URL", "").strip()
    core_token = os.environ.get("J4M_CORE_TOKEN", "").strip()
    if not core_url or not core_token:
        log(
            "J4M_CORE_URL / J4M_CORE_TOKEN missing — the bot has no "
            "door to the core. Refusing to start."
        )
        return 1
    admin_ids = [
        int(a)
        for a in os.environ.get("J4M_BOT_ADMIN_IDS", "").split(",")
        if a.strip().isdigit()
    ]
    bot = Bot(
        core=CoreClient(core_url, core_token),
        transport=TelegramTransport(token),
        username=os.environ.get("J4M_BOT_USERNAME", ""),
        admin_ids=admin_ids,
        sub_base=os.environ.get("J4M_PUBLIC_SUB_BASE", ""),
    )
    log("J4M bot is up; long-polling Telegram.")
    offset = 0
    while True:
        try:
            updates = bot.tg.get_updates(offset, timeout=30)
        except Exception as exc:  # network blip: wait and keep polling
            log(f"getUpdates failed ({exc}); retrying in 5s")
            time.sleep(5)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            try:
                bot.handle_update(update)
            except Exception as exc:  # one bad update must not kill us
                log(f"update {update.get('update_id')} failed: {exc}")


if __name__ == "__main__":
    sys.exit(main())
