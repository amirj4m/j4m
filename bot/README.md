# bot/

The Telegram bot: the only issuance surface. It mints links only for
known users or a valid live invite, hands each user their two permanent
links, and carries the reset buttons (subscription and invite, both with
cooldown and logging). It holds no state of its own; everything goes
through the core's API.
