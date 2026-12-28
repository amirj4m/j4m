# node_agent/

Runs on each node, next to the engine (sing-box). A node is a consumer,
never an owner of truth.

`j4m_node_agent.py` (standard library only):

- Polls the core's `GET /nodes/config` every 30 seconds — the active
  users' engine credentials plus the segment's deployment values — and
  renders the sing-box server config locally.
- Restarts the engine only when the rendered config changed **and**
  passes `sing-box check`. A rejected candidate changes nothing.
- Last-good law: if the core is unreachable, nothing changes — the
  engine keeps serving the config it already runs.
- Sends `POST /nodes/heartbeat` once a minute.
- Node-local secrets (the REALITY private key, the TLS key) are
  generated on the node and read from local files; they never travel.
  The core only holds the REALITY public key, for client links.

Configuration is environment-only; see the module docstring.
