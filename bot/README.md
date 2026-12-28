# bot/

The Telegram bot: the only issuance surface. It mints links only for
known users or a valid live invite, hands each user their two permanent
links, and carries the reset buttons (subscription and invite, both with
cooldown and logging). It holds no state of its own; everything goes
through the core's API.

`j4m_bot.py` — standard library only, Telegram over HTTPS long polling
(no webhook, no inbound ports). Highlights:

- `/start <invite_token>` (deep link) registers a stranger as the
  invite owner's child and binds their Telegram account (one account =
  one user, enforced by the core). No/invalid invite → polite refusal.
- At issuance the bot shows the red anti-sharing warning (config is
  personal, simultaneous-use ceiling, breach = that config revoked;
  the invite link may be shared without limit). Live connection
  counting for the ceiling arrives with the stage-7 stats work — the
  bot does not fake it.
- Menu buttons: my subscription link, my invite link, reset
  subscription, reset invite — resets ask for confirmation, call the
  core, and surface the core's cooldown in Persian.
- `/root` exists only for Telegram IDs in `J4M_BOT_ADMIN_IDS`: it
  prompts for a name and mints a root, returning both links to hand
  over personally. Roots are created manually by Amir only.
- Every `/start` is logged with the sender's `telegram_id` (never the
  invite token) — the owner reads his own ID from the bot log to fill
  `J4M_BOT_ADMIN_IDS`.

Configuration is by environment (`J4M_BOT_TOKEN`, `J4M_BOT_USERNAME`,
`J4M_BOT_ADMIN_IDS`, `J4M_CORE_URL`, `J4M_CORE_TOKEN` — the bot's own
core credential — and `J4M_PUBLIC_SUB_BASE`). With an empty
`J4M_BOT_TOKEN` the bot logs a clear "waiting for token" message and
exits: the staged state until the owner fills the token in himself.

Tests: `python3 -m unittest bot.tests.test_bot -v` — a fake Telegram
transport drives the real bot logic against a real core on a temp DB.
