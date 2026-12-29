#!/usr/bin/env python3
"""J4M edge — the blank relay (design "alef", §4.12).

A dumb TCP/UDP forwarder that sits in front of a node. It holds NO
user keys and NO user data; its entire configuration is a list of
forwards: listen port -> the node's address:port. If it gets blocked
or seized, the loss is one cheap address and a process that knows
nothing worth knowing. The node behind it is configured to accept
connections only from its edges, and user configs only ever contain
the edge's address — never the node's.

The relay is deliberately written against a tiny env contract (below)
and nothing else, so a future Go rewrite is a drop-in replacement:
same variables, same behaviour, faster binary.

Standard library only (asyncio).

Environment:
    J4M_EDGE_TARGET_HOST   the node's address (required)
    J4M_EDGE_LISTEN_HOST   bind address (default: 0.0.0.0)
    J4M_EDGE_TCP_FORWARDS  e.g. "11443:10443" (comma-separated
                           listen:target pairs; may be empty)
    J4M_EDGE_UDP_FORWARDS  e.g. "11443:10443,11843:10843"
    J4M_EDGE_UDP_IDLE_SECONDS  UDP session idle timeout (default: 180)
    J4M_EDGE_CORE_URL      optional: where the core lives, for the
                           concurrency-counting reports. With
                           J4M_EDGE_TOKEN and J4M_EDGE_NAME also set,
                           the edge reports every connection it
                           accepts (the door it arrived on + the real
                           source IP + the time) to the core, which
                           counts distinct source IPs per door owner.
                           The same report carries byte deltas
                           (usage accounting): the edge is the one
                           place every byte passes, so it counts what
                           it relays, per door, per direction and per
                           source IP — up is client -> node, down is
                           node -> client — and the core accumulates
                           the deltas per user per day for the ledger,
                           and reads the per-IP split for the ceiling:
                           only an IP that actually moved traffic
                           counts as a connection there, so a bare
                           scan of a door can no longer impersonate
                           a user (29 Dec 2026). The edge still
                           holds no user data of any kind — a door is
                           just a port number here; without these
                           variables it reports nothing and behaves
                           exactly as before.
                           The same configuration also switches on
                           the heartbeat (stage 8): on the same
                           cadence the edge tells the core "I am
                           alive, and my forward target is/is not
                           answering" — the core's half of telling a
                           blocked edge from a broken one.
    J4M_EDGE_TOKEN         this edge fleet's credential for the core
    J4M_EDGE_NAME          this edge's name in its reports
    J4M_EDGE_REPORT_SECONDS  report cadence (default: 60)

Forwards may name a door RANGE as "20000-20899:10443": every port
in the range listens and forwards to the one target. That is how
the per-user doors are served — the core allocates doors inside
the range the edge was configured with, so a newly minted user
needs no edge change at all.

Self-check: on start, every TCP forward is proven by a real connect
to its target; every UDP forward is probed with a connected socket —
an immediate ICMP refusal means the target port is closed, silence
means "no refusal" (UDP itself has no handshake to prove more). The
results are logged, and the relay serves regardless: a target that is
down at edge start may come back, and the relay must not die for it.
"""

import asyncio
import json
import os
import signal
import sys
import time
import urllib.error
import urllib.request

TARGET_HOST = os.environ.get("J4M_EDGE_TARGET_HOST", "")
LISTEN_HOST = os.environ.get("J4M_EDGE_LISTEN_HOST", "0.0.0.0")
UDP_IDLE_SECONDS = float(os.environ.get("J4M_EDGE_UDP_IDLE_SECONDS", "180"))


def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


#: One forward spec may expand to at most this many listeners (a
#: door range); more is a configuration error, not ambition.
MAX_RANGE_PORTS = 2000


def parse_forwards(spec, what):
    """'11443:10443,11843:10843' -> [(11443, 10443), (11843, 10843)].
    A chunk may be a range, '20000-20002:10443', expanding to one
    forward per port in the range — the per-user doors."""
    forwards = []
    for chunk in (spec or "").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        listen, sep, target = chunk.partition(":")
        if not sep:
            raise SystemExit(f"{what}: bad forward {chunk!r} (want listen:target)")
        try:
            target_port = int(target)
            if "-" in listen:
                lo, _, hi = listen.partition("-")
                lo, hi = int(lo), int(hi)
                if hi < lo or hi - lo + 1 > MAX_RANGE_PORTS:
                    raise SystemExit(
                        f"{what}: bad range {chunk!r} "
                        f"(max {MAX_RANGE_PORTS} ports)")
                forwards.extend(
                    (p, target_port) for p in range(lo, hi + 1))
            else:
                forwards.append((int(listen), target_port))
        except ValueError:
            raise SystemExit(f"{what}: non-numeric port in {chunk!r}")
    return forwards


# -- connection log (concurrency counting) --------------------------------


class ConnectionLog:
    """Accept events for the core's concurrency counting. Every
    connection this edge forwards is recorded once — the door (the
    listen port it arrived on), the real source IP, and the time.
    The reporter sends each event once; the core owns the window
    and the attribution. Events that age past the window unsent are
    dropped: they can no longer count there either."""

    WINDOW_SECONDS = float(
        os.environ.get("J4M_STATS_WINDOW_SECONDS", "600"))

    def __init__(self):
        self.pending = []

    def record(self, door, ip):
        if door is None or ip is None:
            return
        self.pending.append(
            {"door": int(door), "ip": str(ip), "ts": time.time()})

    def take(self):
        cutoff = time.time() - self.WINDOW_SECONDS
        fresh = [e for e in self.pending if e["ts"] >= cutoff]
        self.pending = []
        return fresh

    def put_back(self, events):
        self.pending = events + self.pending


CONNECTION_LOG = ConnectionLog()


class ByteCounter:
    """Byte totals for usage accounting, counted per (door, source
    IP): the core sums the rows back up per door for its usage
    ledger, and reads the per-IP split for the concurrency ceiling
    — only an IP that actually moved traffic counts there, so a
    bare connect (a port scan) leaves no counted bytes behind.
    Counters are cumulative since process start; the reporter
    sends only the delta against the baseline of what the core
    has already acknowledged, and the baseline moves only after a
    report lands (commit). A failed report therefore re-sends the
    same bytes in the next delta — nothing lost, nothing counted
    twice. A restart zeroes counters and baseline together: the
    bytes of at most one report interval vanish, and nothing can
    ever be double-counted. The counters live in memory on
    purpose; the durable ledger is the core's, accumulated from
    these deltas. An add without an IP (ip=None) is the
    unattributed bucket: its rows carry no "ip" field, the core
    ledgers them per door, and they qualify nobody."""

    def __init__(self):
        self.totals = {}    # (door, ip) -> [up, down] since start
        self.reported = {}  # (door, ip) -> [up, down] at last ack

    def add(self, door, up=0, down=0, ip=None):
        if door is None:
            return
        key = (int(door), str(ip) if ip is not None else None)
        t = self.totals.setdefault(key, [0, 0])
        t[0] += int(up)
        t[1] += int(down)

    def deltas(self):
        """Report rows for everything the core has not yet
        acknowledged: [{door, ip, up, down, ts}] — the "ip" field
        is present only on attributed rows. A pure read — nothing
        is marked as sent until commit() runs."""
        rows = []
        t = time.time()
        for (door, ip), (up, down) in sorted(
            self.totals.items(),
            key=lambda kv: (kv[0][0], kv[0][1] or ""),
        ):
            base_up, base_down = self.reported.get((door, ip), (0, 0))
            if up > base_up or down > base_down:
                row = {
                    "door": door,
                    "up": up - base_up,
                    "down": down - base_down,
                    "ts": t,
                }
                if ip is not None:
                    row["ip"] = ip
                rows.append(row)
        return rows

    def commit(self):
        """The last report landed: everything counted so far is
        the new baseline."""
        self.reported = {
            key: (up, down)
            for key, (up, down) in self.totals.items()
        }


BYTE_COUNTER = ByteCounter()


def _post_json(core_url, token, path, payload):
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        core_url.rstrip("/") + path, data=body, method="POST")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=10) as resp:
        resp.read()


def _post_stats(core_url, token, edge_name, events, usage):
    payload = {"edge": edge_name, "connections": events}
    if usage:
        # A core from before usage accounting simply ignores the
        # extra field and the report still lands — the relay and
        # the counting are unaffected; the byte ledger just starts
        # whenever the core learns the field (deploy order: core
        # first, then the edges).
        payload["usage"] = usage
    _post_json(core_url, token, "/edges/stats", payload)


async def stats_reporter(core_url, token, edge_name, interval):
    """Sends the connection log and the byte deltas to the core
    every interval. A failed send keeps both for the next round —
    the events go back in the log and the byte baseline does not
    move; the relay itself never notices any of this. A report
    goes out when either half has something to say: a long-lived
    connection produces bytes long after its accept event was
    reported, and those bytes must not wait for the next new
    connection to be counted."""
    while True:
        await asyncio.sleep(interval)
        events = CONNECTION_LOG.take()
        usage = BYTE_COUNTER.deltas()
        if not events and not usage:
            continue
        try:
            await asyncio.to_thread(
                _post_stats, core_url, token, edge_name, events,
                usage)
        except (urllib.error.URLError, OSError) as e:
            CONNECTION_LOG.put_back(events)
            log(f"stats report failed; keeping {len(events)} "
                f"events: {e}")
        else:
            BYTE_COUNTER.commit()


# -- heartbeat (stage 8) ---------------------------------------------------


def _post_heartbeat(core_url, token, edge_name, target_ok):
    _post_json(core_url, token, "/edges/heartbeat", {
        "edge": edge_name, "ts": time.time(), "target_ok": target_ok,
    })


async def heartbeat_reporter(core_url, token, edge_name, interval,
                             tcp_forwards, udp_forwards):
    """The edge's pulse, on the same cadence as the stats reports —
    sent even when there is nothing else to report, because a silent
    edge is itself a signal (stage 8: the core reads a stale
    heartbeat as "broken", never as "blocked"). target_ok is the
    self-check's verdict on the forward targets: alive-but-unusable
    is a different story from dead, and the edge is the only one who
    can tell them apart from its side."""
    while True:
        await asyncio.sleep(interval)
        try:
            ok = await _target_ok(tcp_forwards, udp_forwards)
            await asyncio.to_thread(
                _post_heartbeat, core_url, token, edge_name, ok)
        except (urllib.error.URLError, OSError) as e:
            log(f"heartbeat failed: {e}")


# -- TCP -----------------------------------------------------------------


async def _pipe(reader, writer, on_bytes=None):
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            if on_bytes is not None:
                on_bytes(len(data))
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.write_eof()
        except (ConnectionError, OSError):
            pass


async def _tcp_handle(client_reader, client_writer, target_port,
                      listen_port=None):
    peername = client_writer.get_extra_info("peername")
    peer_ip = peername[0] if peername else None
    if peername:
        # Counting: which door this connection arrived on, and the
        # real source behind it. Recorded at accept time; the
        # forward itself is unchanged.
        CONNECTION_LOG.record(listen_port, peer_ip)
    try:
        node_reader, node_writer = await asyncio.open_connection(
            TARGET_HOST, target_port
        )
    except OSError:
        client_writer.close()
        return
    # Byte counting rides the pipes themselves: every chunk is
    # counted in the direction it travels, on the door it arrived
    # on, attributed to the connection's source — the core's
    # ceiling counts only IPs that actually moved bytes. Up is
    # client -> node; down is node -> client.
    await asyncio.gather(
        _pipe(client_reader, node_writer,
              lambda n: BYTE_COUNTER.add(listen_port, up=n,
                                         ip=peer_ip)),
        _pipe(node_reader, client_writer,
              lambda n: BYTE_COUNTER.add(listen_port, down=n,
                                         ip=peer_ip)),
    )
    for w in (client_writer, node_writer):
        try:
            w.close()
        except OSError:
            pass


async def serve_tcp(listen_port, target_port):
    server = await asyncio.start_server(
        lambda r, w: _tcp_handle(r, w, target_port, listen_port),
        LISTEN_HOST,
        listen_port,
    )
    log(f"tcp forward {LISTEN_HOST}:{listen_port} -> {TARGET_HOST}:{target_port}")
    return server


# -- UDP -----------------------------------------------------------------


class _UdpUpstream(asyncio.DatagramProtocol):
    """One connected socket to the node for one client session."""

    def __init__(self, relay, client_addr):
        self.relay = relay
        self.client_addr = client_addr
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        # Down: node -> client, counted on the listener's door,
        # attributed to the session's client.
        BYTE_COUNTER.add(self.relay.listen_port, down=len(data),
                         ip=self.client_addr[0])
        self.relay.send_to_client(data, self.client_addr)

    def error_received(self, exc):
        pass  # a dead session is reaped by the idle timer like any other

    def connection_lost(self, exc):
        self.relay.drop_session(self.client_addr)


class _UdpListener(asyncio.DatagramProtocol):
    """The edge's UDP ear for one forward. Keeps one upstream socket
    per client address so replies find their way back; sessions die
    after the idle timeout."""

    def __init__(self, target_port, listen_port=None):
        self.target_port = target_port
        self.listen_port = listen_port
        self.transport = None
        # client_addr -> {"transport": upstream transport or None while
        # it is being opened, "pending": [datagrams waiting for it],
        # "timer": idle-expiry handle}
        self.sessions = {}

    def connection_made(self, transport):
        self.transport = transport

    def send_to_client(self, data, client_addr):
        if self.transport is not None:
            self.transport.sendto(data, client_addr)

    def drop_session(self, client_addr):
        entry = self.sessions.pop(client_addr, None)
        if entry is not None and entry["timer"] is not None:
            entry["timer"].cancel()

    def _arm_timer(self, client_addr):
        entry = self.sessions.get(client_addr)
        if entry is None:
            return
        if entry["timer"] is not None:
            entry["timer"].cancel()
        entry["timer"] = asyncio.get_running_loop().call_later(
            UDP_IDLE_SECONDS, self._expire, client_addr
        )

    def _expire(self, client_addr):
        entry = self.sessions.pop(client_addr, None)
        if entry is not None and entry["transport"] is not None:
            entry["transport"].close()

    def datagram_received(self, data, addr):
        # Up: client -> node. Counted at receipt on this door,
        # attributed to the sender — the datagram crossed the edge
        # addressed to the node, whether it rides an open session
        # or waits for one.
        BYTE_COUNTER.add(self.listen_port, up=len(data), ip=addr[0])
        entry = self.sessions.get(addr)
        if entry is None:
            entry = {"transport": None, "pending": [data], "timer": None}
            self.sessions[addr] = entry
            self._arm_timer(addr)
            asyncio.get_running_loop().create_task(self._open(addr, entry))
            return
        if entry["transport"] is not None:
            entry["transport"].sendto(data)
            self._arm_timer(addr)
        else:
            entry["pending"].append(data)

    async def _open(self, client_addr, entry):
        # Counting: one event per UDP session, on the door it
        # arrived on (see the TCP path).
        CONNECTION_LOG.record(self.listen_port, client_addr[0])
        loop = asyncio.get_running_loop()
        try:
            transport, _ = await loop.create_datagram_endpoint(
                lambda: _UdpUpstream(self, client_addr),
                remote_addr=(TARGET_HOST, self.target_port),
            )
        except OSError:
            self.sessions.pop(client_addr, None)
            return
        if self.sessions.get(client_addr) is not entry:
            transport.close()  # session expired while we were opening
            return
        entry["transport"] = transport
        for data in entry["pending"]:
            transport.sendto(data)
        entry["pending"] = []
        self._arm_timer(client_addr)


async def serve_udp(listen_port, target_port):
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: _UdpListener(target_port, listen_port),
        local_addr=(LISTEN_HOST, listen_port),
    )
    log(f"udp forward {LISTEN_HOST}:{listen_port} -> {TARGET_HOST}:{target_port}")
    return transport


# -- self-check ------------------------------------------------------------


async def check_tcp(target_port):
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(TARGET_HOST, target_port), timeout=3
        )
        writer.close()
        return "OK (target accepted a TCP connection)"
    except OSError as e:
        return f"FAIL (target unreachable: {e})"
    except asyncio.TimeoutError:
        return "FAIL (target connect timed out)"


async def check_udp(target_port):
    """Best-effort UDP probe: on a connected socket, an ICMP refusal
    (closed port) shows up as an error; silence proves only that."""
    loop = asyncio.get_running_loop()
    refused = loop.create_future()

    class Probe(asyncio.DatagramProtocol):
        def error_received(self, exc):
            if not refused.done():
                refused.set_result(True)

        def datagram_received(self, data, addr):
            if not refused.done():
                refused.set_result(False)

    transport, _ = await loop.create_datagram_endpoint(
        Probe, remote_addr=(TARGET_HOST, target_port)
    )
    try:
        try:
            transport.sendto(b"\x00")
        except OSError as e:
            return f"PROBE ERROR (could not send the probe: {e})"
        try:
            hit = await asyncio.wait_for(asyncio.shield(refused), timeout=1.5)
            return (
                "FAIL (target port refused the probe — likely closed)"
                if hit
                else "OK (target answered the probe)"
            )
        except asyncio.TimeoutError:
            return "OK (no refusal — UDP has no handshake to prove more)"
    finally:
        transport.close()


async def _target_ok(tcp_forwards, udp_forwards):
    """The self-check as one boolean, for the heartbeat: every
    distinct TCP target accepted a connection, and no UDP target
    outright refused its probe. Probed once per distinct target —
    a door range shares one target (see self_check)."""
    ok = True
    seen = set()
    for _listen, target_port in tcp_forwards:
        if target_port in seen:
            continue
        seen.add(target_port)
        if not (await check_tcp(target_port)).startswith("OK"):
            ok = False
    seen = set()
    for _listen, target_port in udp_forwards:
        if target_port in seen:
            continue
        seen.add(target_port)
        if (await check_udp(target_port)).startswith("FAIL"):
            ok = False
    return ok


async def self_check(tcp_forwards, udp_forwards):
    # A door range forwards a hundred doors at one target; probing
    # the same target a hundred times proves nothing extra, so the
    # check runs once per distinct target.
    seen = set()
    for listen_port, target_port in tcp_forwards:
        if ("tcp", target_port) in seen:
            continue
        seen.add(("tcp", target_port))
        result = await check_tcp(target_port)
        log(f"self-check tcp {listen_port}->{target_port}: {result}")
    seen = set()
    for listen_port, target_port in udp_forwards:
        if ("udp", target_port) in seen:
            continue
        seen.add(("udp", target_port))
        result = await check_udp(target_port)
        log(f"self-check udp {listen_port}->{target_port}: {result}")


# -- main ------------------------------------------------------------------


async def run():
    if not TARGET_HOST:
        raise SystemExit("J4M_EDGE_TARGET_HOST is not set; refusing to start")
    tcp_forwards = parse_forwards(
        os.environ.get("J4M_EDGE_TCP_FORWARDS", ""), "J4M_EDGE_TCP_FORWARDS"
    )
    udp_forwards = parse_forwards(
        os.environ.get("J4M_EDGE_UDP_FORWARDS", ""), "J4M_EDGE_UDP_FORWARDS"
    )
    if not tcp_forwards and not udp_forwards:
        raise SystemExit("no forwards configured; refusing to start")

    await self_check(tcp_forwards, udp_forwards)

    closers = []
    for listen_port, target_port in tcp_forwards:
        closers.append(await serve_tcp(listen_port, target_port))
    for listen_port, target_port in udp_forwards:
        closers.append(await serve_udp(listen_port, target_port))
    log(f"edge up: {len(tcp_forwards)} tcp + {len(udp_forwards)} udp forwards")

    # Counting reports are opt-in by configuration: an edge with no
    # core coordinates reports nothing and is exactly the dumb relay
    # it was before.
    core_url = os.environ.get("J4M_EDGE_CORE_URL", "")
    edge_token = os.environ.get("J4M_EDGE_TOKEN", "")
    edge_name = os.environ.get("J4M_EDGE_NAME", "")
    reporter = None
    heartbeat = None
    if core_url and edge_token and edge_name:
        interval = float(os.environ.get("J4M_EDGE_REPORT_SECONDS", "60"))
        reporter = asyncio.get_running_loop().create_task(
            stats_reporter(core_url, edge_token, edge_name, interval))
        heartbeat = asyncio.get_running_loop().create_task(
            heartbeat_reporter(core_url, edge_token, edge_name,
                               interval, tcp_forwards, udp_forwards))
        log(f"stats reporting on: every {interval:g}s to the core "
            f"as '{edge_name}'")
        log(f"heartbeat on: every {interval:g}s as '{edge_name}'")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    log("edge shutting down")
    if reporter is not None:
        reporter.cancel()
    if heartbeat is not None:
        heartbeat.cancel()
    for c in closers:
        c.close()


if __name__ == "__main__":
    asyncio.run(run())
