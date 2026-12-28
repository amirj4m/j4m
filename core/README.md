# core/

The single-writer core service: the one owner of all state (users and
the invite tree, the two permanent links per user, segments, nodes,
edges, costs, and the event log). Everything else asks the core through
its internal API; nothing else writes the database.
