# J4M

J4M is a hosted VPN service for ordinary people in places where the open internet keeps getting cut off. Nobody has to install anything exotic or understand how it works: each person gets one personal subscription link that works in the standard client apps they already know, and we take care of everything behind it.

## The ideas it is built on

- **Two permanent links per user.** A private subscription link — exactly one live config per person, and resetting it kills the old one on the spot — and an invite link that can be shared as widely as they like. Whoever joins through an invite becomes that user's child in the invite tree, so when a config leaks, the leak traces back to the leaker. Only the leaker ever burns; the parent never does.
- **One writer for the truth.** A small core service owns all state — users, the tree, links, nodes, costs. The bot, the panel and the nodes never touch the data directly; they ask the core.
- **Users only ever see a blank door.** Configs point at cheap relay edges that hold nothing and know nothing; they just forward traffic. The real nodes hide behind them, and the core is never in the traffic path at all.
- **The engine is replaceable.** The core keeps a neutral model and renders it per engine: sing-box first (VLESS+REALITY, Hysteria2, TUIC), xray built and tested alongside as a hot spare. Switching engines is a toggle, not a rebuild.
- **Blocked edges replace themselves.** When an edge gets blocked, the system notices on its own, spins up a fresh one and rewrites the same permanent links. Nobody has to do anything — least of all the users.
- **Open code, zero secrets in it.** The repository is public from day one, and that is safe because no key, token or live address ever lives in it. A pre-commit guard checks every commit for exactly that.

## Layout

- `core/` — the single-writer core service
- `renderers/` — per-engine config renderers
- `bot/` — the Telegram bot that issues links
- `panel/` — the admin panel
- `node_agent/` — the agent that runs on each node
- `edge/` — the blank relay
- `eye/` — the in-country reachability probe
- `docs/` — notes

## Status

Design closed on 28 December 2026; every open question was argued and settled before a line of code was written. The build is under way, stage by stage: the foundation and the core service are in, subscription rendering comes next.
