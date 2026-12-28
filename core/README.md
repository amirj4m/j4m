# core/

The single-writer core service: the one owner of all state (users and
the invite tree, the two permanent links per user, segments, nodes,
edges, costs, and the event log). Everything else asks the core through
its internal API; nothing else writes the database.

## Running it

Standard library only; Python 3 is all it needs:

    J4M_CORE_TOKEN=<token> python3 core/j4m_core.py

Optional: `J4M_CORE_DB` (SQLite path), `J4M_CORE_HOST`, `J4M_CORE_PORT`,
`J4M_RESET_COOLDOWN_SECONDS` (default 3600). The core refuses to start
without a token; the token is read from the environment, never from code.

## Internal API (bearer token required)

- `POST /admin/roots` — create a root user; returns the user and both
  permanent links (subscription + invite).
- `GET /users/{id}` — one user. `GET /users/{id}/links` — its two live
  tokens.
- `POST /register` — with a live invite token: creates a child of the
  invite's owner, with its own two links. Revoked invites fail.
- `POST /subscriptions/reset` — the old subscription token dies at once
  and a new one is issued; a cooldown applies; an event is logged.
- `POST /invites/reset` — same for the invite token. The tree does not
  change: children keep their parent.
- `GET /events` — the event log. Every mutation writes a row.

## Tests

    python3 -m unittest core.tests.test_core -v
