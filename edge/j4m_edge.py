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

Self-check: on start, every TCP forward is proven by a real connect
to its target; every UDP forward is probed with a connected socket —
an immediate ICMP refusal means the target port is closed, silence
means "no refusal" (UDP itself has no handshake to prove more). The
results are logged, and the relay serves regardless: a target that is
down at edge start may come back, and the relay must not die for it.
"""

import asyncio
import os
import signal
import sys
import time

TARGET_HOST = os.environ.get("J4M_EDGE_TARGET_HOST", "")
LISTEN_HOST = os.environ.get("J4M_EDGE_LISTEN_HOST", "0.0.0.0")
UDP_IDLE_SECONDS = float(os.environ.get("J4M_EDGE_UDP_IDLE_SECONDS", "180"))


def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def parse_forwards(spec, what):
    """'11443:10443,11843:10843' -> [(11443, 10443), (11843, 10843)]."""
    forwards = []
    for chunk in (spec or "").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        listen, sep, target = chunk.partition(":")
        if not sep:
            raise SystemExit(f"{what}: bad forward {chunk!r} (want listen:target)")
        try:
            forwards.append((int(listen), int(target)))
        except ValueError:
            raise SystemExit(f"{what}: non-numeric port in {chunk!r}")
    return forwards


# -- TCP -----------------------------------------------------------------


async def _pipe(reader, writer):
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.write_eof()
        except (ConnectionError, OSError):
            pass


async def _tcp_handle(client_reader, client_writer, target_port):
    try:
        node_reader, node_writer = await asyncio.open_connection(
            TARGET_HOST, target_port
        )
    except OSError:
        client_writer.close()
        return
    await asyncio.gather(
        _pipe(client_reader, node_writer),
        _pipe(node_reader, client_writer),
    )
    for w in (client_writer, node_writer):
        try:
            w.close()
        except OSError:
            pass


async def serve_tcp(listen_port, target_port):
    server = await asyncio.start_server(
        lambda r, w: _tcp_handle(r, w, target_port),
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
        self.relay.send_to_client(data, self.client_addr)

    def error_received(self, exc):
        pass  # a dead session is reaped by the idle timer like any other

    def connection_lost(self, exc):
        self.relay.drop_session(self.client_addr)


class _UdpListener(asyncio.DatagramProtocol):
    """The edge's UDP ear for one forward. Keeps one upstream socket
    per client address so replies find their way back; sessions die
    after the idle timeout."""

    def __init__(self, target_port):
        self.target_port = target_port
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
        lambda: _UdpListener(target_port),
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


async def self_check(tcp_forwards, udp_forwards):
    for listen_port, target_port in tcp_forwards:
        result = await check_tcp(target_port)
        log(f"self-check tcp {listen_port}->{target_port}: {result}")
    for listen_port, target_port in udp_forwards:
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

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    log("edge shutting down")
    for c in closers:
        c.close()


if __name__ == "__main__":
    asyncio.run(run())
