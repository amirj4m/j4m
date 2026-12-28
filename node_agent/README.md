# node_agent/

Runs on each node. Pulls its rendered config from the core, keeps
serving the last good config if the core is unreachable, and sends a
heartbeat every minute. A node is a consumer, never an owner of truth.
