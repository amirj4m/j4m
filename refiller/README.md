# refiller/

The standby refiller: a small daemon that watches the edge fleet
and rebuilds a missing standby edge by itself, so an automatic
rotation never leaves a segment without its spare.

## Pieces

| File | What it is |
|---|---|
| `j4m_refiller.py` | The daemon. Runs on the old droplet as a user systemd service (`j4m-refiller.service`), polling the fleet every 5 minutes. |
| `fleet_helper.py` | The daemon's hands on the core box: a read-mostly helper deployed to the core that answers the fleet view and posts edge registrations through the core's own admin API. The panel token is read and used on the core box and never leaves it. |
| `refiller.env.example` | The daemon's environment contract. The live env file exists only on the droplet (mode 600). |
| `tests/` | The decision logic under fakes: grace, cooldown, daily cap, kill switch. |

The new box itself is set up by `edge/provision_edge.sh`, the
codified form of the production edges' manual setup.

## When it acts

A segment with an active edge but **no live standby** — the standby
was consumed by a rotation, or it died — continuously for more
than the grace window (10 min). Then, if the restraints allow
(one refill in flight, 6 h per-segment cooldown, at most 2 refills
per rolling 24 h), it:

1. creates a DigitalOcean droplet (`web-NN`, Frankfurt, falling
   back to Amsterdam) with the account's SSH keys plus its own
   dedicated key;
2. opens the core's firewall to the new address, exactly like the
   existing edges;
3. fetches the fleet edge credential from the core box over the
   SSH bridge (staging file, shredded after) and provisions the
   box with `edge/provision_edge.sh`;
4. registers the new edge in the core as the segment's standby;
5. verifies its heartbeat lands, alive and reaching its target.

A failed step stops the refill, is logged with the step's name,
and waits out the cooldown. The daemon never changes an edge
assignment and never triggers a rotation.

## Activation

Shipped with the kill switch off (detect mode): it logs what it
would do and touches nothing. Activation is one operator step —
place a scoped DigitalOcean token in `~/j4m-refiller/refiller.env`
on the droplet and set `J4M_REFILLER_ENABLED=1`.
