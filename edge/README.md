# edge/

The blank relay (design "alef"): a dumb TCP/UDP forwarder in front of a
node. It holds no user keys and no user data; if it gets blocked or
seized, the loss is one cheap address. The node behind it accepts
connections only from its edges.
