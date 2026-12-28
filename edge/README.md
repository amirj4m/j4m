# edge/

The blank relay (design "alef"): a dumb TCP/UDP forwarder in front of a
node. It holds no user keys and no user data; if it gets blocked or
seized, the loss is one cheap address. The node behind it accepts
connections only from its edges.

## `j4m_edge.py`

Python 3, standard library only (asyncio). Its whole configuration is
a list of port forwards — listen port → the node's address:port:

| Variable | Meaning |
|---|---|
| `J4M_EDGE_TARGET_HOST` | the node's address (required) |
| `J4M_EDGE_LISTEN_HOST` | bind address (default `0.0.0.0`) |
| `J4M_EDGE_TCP_FORWARDS` | e.g. `11443:10443` (comma-separated `listen:target`) |
| `J4M_EDGE_UDP_FORWARDS` | e.g. `11443:10443,11843:10843` |
| `J4M_EDGE_UDP_IDLE_SECONDS` | UDP session idle timeout (default 180) |

On start it self-checks every forward against the target (a real TCP
connect; a best-effort UDP probe) and logs the results. UDP sessions
are tracked per client address so replies find their way back.

The env contract above is the program's whole interface: a future Go
rewrite keeps the same variables and behaviour and drops in as a
faster binary.
