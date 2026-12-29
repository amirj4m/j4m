#!/usr/bin/env python3
"""Tests for the J4M blank edge relay.

Stands up throwaway TCP and UDP echo servers as the fake "node", runs
the real edge in front of them, and proves bytes flow through both
transports — plus that the startup self-check reports the targets
reachable. Standard library only:
    python3 -m unittest edge.tests.test_edge -v
"""

import os
import socket
import subprocess
import sys
import threading
import time
import unittest

REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
EDGE_PY = os.path.join(REPO_ROOT, "edge", "j4m_edge.py")


def free_port(socktype):
    s = socket.socket(socket.AF_INET, socktype)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def udp_loopback_available():
    """Some sandboxes forbid UDP outright (even on loopback). Where
    UDP cannot run at all, the UDP tests skip — the relay's UDP path
    is then proven by the on-server end-to-end verification instead
    (Hysteria2/TUIC through the deployed edge)."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    cli = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        srv.bind(("127.0.0.1", 0))
        srv.settimeout(2)
        cli.sendto(b"probe", srv.getsockname())
        srv.recvfrom(64)
        return True
    except OSError:
        return False
    finally:
        srv.close()
        cli.close()


UDP_OK = udp_loopback_available()
UDP_SKIP_REASON = "UDP is not permitted in this environment"


class TcpEcho(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.port = free_port(socket.SOCK_STREAM)
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", self.port))
        self.sock.listen(5)

    def run(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._echo, args=(conn,), daemon=True).start()

    @staticmethod
    def _echo(conn):
        with conn:
            while True:
                data = conn.recv(65536)
                if not data:
                    return
                conn.sendall(data)


class UdpEcho(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.port = free_port(socket.SOCK_DGRAM)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", self.port))

    def run(self):
        while True:
            try:
                data, addr = self.sock.recvfrom(65536)
            except OSError:
                return
            self.sock.sendto(data, addr)


class ParseForwardsTest(unittest.TestCase):
    def test_range_expands(self):
        sys.path.insert(0, os.path.join(REPO_ROOT, "edge"))
        import j4m_edge
        self.assertEqual(
            j4m_edge.parse_forwards("20000-20002:10443", "test"),
            [(20000, 10443), (20001, 10443), (20002, 10443)])
        self.assertEqual(
            j4m_edge.parse_forwards("443:10443,8443:10843", "test"),
            [(443, 10443), (8443, 10843)])
        with self.assertRaises(SystemExit):
            j4m_edge.parse_forwards("1-99999:10443", "test")


class ByteCounterTest(unittest.TestCase):
    """Usage accounting, edge half: deltas are measured against
    the last acknowledged baseline, so a failed report re-sends
    and a restart can never double-count."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(REPO_ROOT, "edge"))
        import j4m_edge
        cls.mod = j4m_edge

    def test_deltas_commit_and_resend(self):
        c = self.mod.ByteCounter()
        c.add(20000, up=100, down=40)
        rows = c.deltas()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["door"], 20000)
        self.assertEqual((rows[0]["up"], rows[0]["down"]), (100, 40))
        # Not committed (the report failed): the same bytes are
        # offered again, joined by whatever arrived since.
        c.add(20000, up=50)
        rows = c.deltas()
        self.assertEqual((rows[0]["up"], rows[0]["down"]), (150, 40))
        # Committed: the baseline moves and the door goes quiet.
        c.commit()
        self.assertEqual(c.deltas(), [])
        c.add(20000, down=7)
        rows = c.deltas()
        self.assertEqual((rows[0]["up"], rows[0]["down"]), (0, 7))

    def test_deltas_split_by_ip(self):
        """Bytes are counted per (door, source IP): the core sums
        the split back up per door for its ledger, and reads the
        split itself for the ceiling — an IP counts there only if
        it actually moved traffic."""
        c = self.mod.ByteCounter()
        c.add(20000, up=100, down=40, ip="198.51.100.1")
        c.add(20000, up=7, down=3, ip="198.51.100.2")
        c.add(20000, up=5, down=5)  # the unattributed bucket
        rows = c.deltas()
        self.assertEqual(len(rows), 3)
        by_ip = {r.get("ip"): r for r in rows}
        self.assertEqual(
            (by_ip["198.51.100.1"]["up"],
             by_ip["198.51.100.1"]["down"]), (100, 40))
        self.assertEqual(
            (by_ip["198.51.100.2"]["up"],
             by_ip["198.51.100.2"]["down"]), (7, 3))
        # Unattributed rows carry no ip field at all, so an older
        # core reads them exactly as it always did.
        self.assertNotIn("ip", by_ip[None])
        # The per-door total is the sum of the split — the ledger
        # the core builds from these rows is unchanged.
        self.assertEqual(sum(r["up"] for r in rows), 112)
        self.assertEqual(sum(r["down"] for r in rows), 48)
        # Commit moves each (door, ip) baseline independently.
        c.commit()
        self.assertEqual(c.deltas(), [])
        c.add(20000, up=1, ip="198.51.100.1")
        rows = c.deltas()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ip"], "198.51.100.1")
        self.assertEqual(rows[0]["up"], 1)

    def test_fresh_counter_starts_at_zero(self):
        # A restarted edge is a fresh counter: totals and baseline
        # are both zero, so its first delta is only what it relayed
        # since it came up — never a replay of a previous life.
        c = self.mod.ByteCounter()
        self.assertEqual(c.deltas(), [])
        c.add(20001, up=10, down=10)
        rows = c.deltas()
        self.assertEqual((rows[0]["up"], rows[0]["down"]), (10, 10))
        # A doorless add (an uncounted forward) is ignored.
        c.add(None, up=999)
        self.assertEqual(len(c.deltas()), 1)


class _FakeCore(threading.Thread):
    """A one-endpoint HTTP server that records what the edge sends
    it — the counting reporter test's stand-in for the real core."""

    def __init__(self):
        super().__init__(daemon=True)
        from http.server import BaseHTTPRequestHandler, HTTPServer
        self.posts = []

        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode()
                outer.posts.append({
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "body": body,
                })
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]

    def run(self):
        self.server.serve_forever()


class EdgeStatsReportTest(unittest.TestCase):
    """Concurrency counting, edge half: with core coordinates in its
    env, the edge reports each accepted connection (the door it
    arrived on + the real source IP) to the core."""

    @classmethod
    def setUpClass(cls):
        cls.node = TcpEcho()
        cls.node.start()
        cls.core = _FakeCore()
        cls.core.start()
        cls.listen = free_port(socket.SOCK_STREAM)
        env = dict(
            os.environ,
            J4M_EDGE_TARGET_HOST="127.0.0.1",
            J4M_EDGE_LISTEN_HOST="127.0.0.1",
            J4M_EDGE_TCP_FORWARDS=f"{cls.listen}:{cls.node.port}",
            J4M_EDGE_CORE_URL=f"http://127.0.0.1:{cls.core.port}",
            J4M_EDGE_TOKEN="throwaway-edge-token",
            J4M_EDGE_NAME="edge-test",
            J4M_EDGE_REPORT_SECONDS="1",
        )
        cls.proc = subprocess.Popen(
            [sys.executable, EDGE_PY],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                with socket.create_connection(
                    ("127.0.0.1", cls.listen), timeout=1
                ):
                    return
            except OSError:
                if cls.proc.poll() is not None:
                    out = cls.proc.stdout.read().decode()
                    raise RuntimeError(f"edge exited early:\n{out}")
                time.sleep(0.1)
        raise RuntimeError("edge did not come up in time")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()

    def test_heartbeat_is_posted_without_any_connections(self):
        # Stage 8: the pulse goes out on the report cadence even
        # when the edge has forwarded nothing at all — a silent edge
        # is a signal, so the edge must speak when it has nothing
        # else to say. The echo target is up, so target_ok is true.
        import json
        deadline = time.time() + 10
        beats = []
        while time.time() < deadline:
            beats = [
                json.loads(p["body"]) for p in self.core.posts
                if p["path"] == "/edges/heartbeat"
            ]
            if beats:
                break
            time.sleep(0.2)
        self.assertTrue(beats, "the edge sent no heartbeat")
        beat = beats[-1]
        self.assertEqual(beat["edge"], "edge-test")
        self.assertIs(beat["target_ok"], True)

    def test_connection_is_reported_with_door_and_source(self):
        import json
        with socket.create_connection(
            ("127.0.0.1", self.listen), timeout=5
        ) as s:
            s.sendall(b"count me")
            s.recv(65536)
        deadline = time.time() + 10
        seen = []
        while time.time() < deadline:
            for post in self.core.posts:
                if post["path"] != "/edges/stats":
                    continue
                self.assertEqual(post["auth"],
                                 "Bearer throwaway-edge-token")
                body = json.loads(post["body"])
                self.assertEqual(body["edge"], "edge-test")
                seen.extend(body["connections"])
            if seen:
                break
            time.sleep(0.2)
        self.assertTrue(seen, "the edge reported no connections")
        event = seen[-1]
        self.assertEqual(event["door"], self.listen)
        self.assertEqual(event["ip"], "127.0.0.1")


class EdgeUsageReportTest(unittest.TestCase):
    """Usage accounting over the wire: bytes pushed through a door
    arrive at the core as per-door deltas, and an edge restart
    mid-stream neither loses (beyond the unreported tail) nor
    double-counts."""

    PAYLOAD = b"u" * 100_000

    @classmethod
    def setUpClass(cls):
        cls.node = TcpEcho()
        cls.node.start()
        cls.udp_node = UdpEcho()
        cls.udp_node.start()
        cls.core = _FakeCore()
        cls.core.start()
        cls.listen = free_port(socket.SOCK_STREAM)
        cls.udp_listen = free_port(socket.SOCK_DGRAM)

    def _start_edge(self):
        env = dict(
            os.environ,
            J4M_EDGE_TARGET_HOST="127.0.0.1",
            J4M_EDGE_LISTEN_HOST="127.0.0.1",
            J4M_EDGE_TCP_FORWARDS=f"{self.listen}:{self.node.port}",
            J4M_EDGE_UDP_FORWARDS=f"{self.udp_listen}:{self.udp_node.port}",
            J4M_EDGE_CORE_URL=f"http://127.0.0.1:{self.core.port}",
            J4M_EDGE_TOKEN="throwaway-edge-token",
            J4M_EDGE_NAME="edge-usage-test",
            J4M_EDGE_REPORT_SECONDS="1",
        )
        proc = subprocess.Popen(
            [sys.executable, EDGE_PY],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                with socket.create_connection(
                    ("127.0.0.1", self.listen), timeout=1
                ):
                    return proc
            except OSError:
                if proc.poll() is not None:
                    out = proc.stdout.read().decode()
                    raise RuntimeError(f"edge exited early:\n{out}")
                time.sleep(0.1)
        raise RuntimeError("edge did not come up in time")

    @staticmethod
    def _stop(proc):
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    def _usage_totals(self):
        import json
        up = down = 0
        for post in self.core.posts:
            if post["path"] != "/edges/stats":
                continue
            body = json.loads(post["body"])
            for row in body.get("usage", []):
                if row["door"] == self.listen:
                    up += row["up"]
                    down += row["down"]
        return up, down

    def _udp_usage_totals(self):
        import json
        up = down = 0
        for post in self.core.posts:
            if post["path"] != "/edges/stats":
                continue
            body = json.loads(post["body"])
            for row in body.get("usage", []):
                if row["door"] == self.udp_listen:
                    up += row["up"]
                    down += row["down"]
        return up, down

    def _push_tcp(self):
        with socket.create_connection(
            ("127.0.0.1", self.listen), timeout=10
        ) as s:
            s.sendall(self.PAYLOAD)
            got = b""
            while len(got) < len(self.PAYLOAD):
                chunk = s.recv(65536)
                if not chunk:
                    break
                got += chunk
        self.assertEqual(got, self.PAYLOAD)

    def _wait_usage(self, base, want_up, want_down, udp=False):
        """Poll until the reported deltas beyond `base` reach the
        wanted amounts; return the actual beyond-base totals. The
        fake core is shared by the whole class, so every test
        measures from its own baseline."""
        totals = self._udp_usage_totals if udp else self._usage_totals
        deadline = time.time() + 15
        while time.time() < deadline:
            up, down = totals()
            if up - base[0] >= want_up and down - base[1] >= want_down:
                return up - base[0], down - base[1]
            time.sleep(0.2)
        up, down = totals()
        return up - base[0], down - base[1]

    def test_tcp_bytes_are_counted_per_door(self):
        base = self._usage_totals()
        posts_before = len(self.core.posts)
        proc = self._start_edge()
        try:
            self._push_tcp()
            up, down = self._wait_usage(
                base, len(self.PAYLOAD), len(self.PAYLOAD))
            self.assertEqual(up, len(self.PAYLOAD))
            self.assertEqual(down, len(self.PAYLOAD))
            # The rows are attributed to their source: the core's
            # concurrency ceiling reads this per-IP split, so the
            # push above must arrive under 127.0.0.1.
            import json
            attributed = any(
                row.get("ip") == "127.0.0.1"
                for post in self.core.posts[posts_before:]
                if post["path"] == "/edges/stats"
                for row in json.loads(post["body"]).get("usage", [])
                if row["door"] == self.listen)
            self.assertTrue(attributed)
        finally:
            self._stop(proc)

    def test_restart_does_not_double_count(self):
        base = self._usage_totals()
        proc = self._start_edge()
        try:
            self._push_tcp()
            up, down = self._wait_usage(
                base, len(self.PAYLOAD), len(self.PAYLOAD))
            self.assertEqual((up, down),
                             (len(self.PAYLOAD), len(self.PAYLOAD)))
        finally:
            self._stop(proc)
        # A fresh edge on the same door: what it relays is counted
        # once more — across both lives the ledger grows by exactly
        # two payloads, not a byte more.
        proc = self._start_edge()
        try:
            self._push_tcp()
            up, down = self._wait_usage(
                base, 2 * len(self.PAYLOAD), 2 * len(self.PAYLOAD))
            self.assertEqual((up, down),
                             (2 * len(self.PAYLOAD),
                              2 * len(self.PAYLOAD)))
        finally:
            self._stop(proc)

    @unittest.skipUnless(UDP_OK, UDP_SKIP_REASON)
    def test_udp_bytes_are_counted_per_door(self):
        base = self._udp_usage_totals()
        proc = self._start_edge()
        try:
            sent = [b"a" * 1000, b"b" * 2000, b"c" * 3000]
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(5)
            try:
                for dgram in sent:
                    s.sendto(dgram, ("127.0.0.1", self.udp_listen))
                    got, _ = s.recvfrom(65536)
                    self.assertEqual(got, dgram)
            finally:
                s.close()
            total = sum(len(d) for d in sent)
            up, down = self._wait_usage(base, total, total, udp=True)
            self.assertEqual((up, down), (total, total))
        finally:
            self._stop(proc)


class EdgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tcp_node = TcpEcho()
        cls.tcp_node.start()
        cls.udp_node = UdpEcho()
        cls.udp_node.start()
        cls.tcp_listen = free_port(socket.SOCK_STREAM)
        cls.udp_listen = free_port(socket.SOCK_DGRAM)
        env = dict(
            os.environ,
            J4M_EDGE_TARGET_HOST="127.0.0.1",
            J4M_EDGE_LISTEN_HOST="127.0.0.1",
            J4M_EDGE_TCP_FORWARDS=f"{cls.tcp_listen}:{cls.tcp_node.port}",
            J4M_EDGE_UDP_FORWARDS=f"{cls.udp_listen}:{cls.udp_node.port}",
        )
        cls.proc = subprocess.Popen(
            [sys.executable, EDGE_PY],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        # Wait until the TCP listener accepts (edge finished starting).
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                with socket.create_connection(
                    ("127.0.0.1", cls.tcp_listen), timeout=1
                ):
                    return
            except OSError:
                if cls.proc.poll() is not None:
                    out = cls.proc.stdout.read().decode()
                    raise RuntimeError(f"edge exited early:\n{out}")
                time.sleep(0.1)
        raise RuntimeError("edge did not come up in time")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            out, _ = cls.proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
            out, _ = cls.proc.communicate()
        cls.edge_output = out.decode()

    def test_tcp_forward_passes_bytes(self):
        with socket.create_connection(
            ("127.0.0.1", self.tcp_listen), timeout=5
        ) as s:
            s.sendall(b"ping-through-the-blank-edge")
            got = s.recv(65536)
        self.assertEqual(got, b"ping-through-the-blank-edge")

    @unittest.skipUnless(UDP_OK, UDP_SKIP_REASON)
    def test_udp_forward_passes_datagrams_both_ways(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(5)
        try:
            s.sendto(b"first", ("127.0.0.1", self.udp_listen))
            got, _ = s.recvfrom(65536)
            self.assertEqual(got, b"first")
            # Same client socket = same session; must keep working.
            s.sendto(b"second", ("127.0.0.1", self.udp_listen))
            got, _ = s.recvfrom(65536)
            self.assertEqual(got, b"second")
        finally:
            s.close()

    @unittest.skipUnless(UDP_OK, UDP_SKIP_REASON)
    def test_udp_two_clients_do_not_cross(self):
        replies = {}
        socks = []
        try:
            for name in (b"client-a", b"client-b"):
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.settimeout(5)
                s.sendto(name, ("127.0.0.1", self.udp_listen))
                socks.append((name, s))
            for name, s in socks:
                got, _ = s.recvfrom(65536)
                replies[name] = got
        finally:
            for _, s in socks:
                s.close()
        self.assertEqual(replies[b"client-a"], b"client-a")
        self.assertEqual(replies[b"client-b"], b"client-b")

    def test_self_check_ran_and_found_targets(self):
        # The self-check runs before the listeners come up; poll the
        # process output is not possible without ending it, so check
        # the log after teardown instead — done in tearDownClass order
        # this test simply re-verifies via a fresh short-lived edge.
        env = dict(
            os.environ,
            J4M_EDGE_TARGET_HOST="127.0.0.1",
            J4M_EDGE_LISTEN_HOST="127.0.0.1",
            J4M_EDGE_TCP_FORWARDS=f"{free_port(socket.SOCK_STREAM)}:{self.tcp_node.port}",
            J4M_EDGE_UDP_FORWARDS=f"{free_port(socket.SOCK_DGRAM)}:{self.udp_node.port}",
        )
        proc = subprocess.Popen(
            [sys.executable, EDGE_PY],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        time.sleep(3)
        proc.terminate()
        out, _ = proc.communicate(timeout=5)
        text = out.decode()
        self.assertIn("self-check tcp", text)
        self.assertIn("self-check udp", text)
        self.assertIn("OK (target accepted a TCP connection)", text)


if __name__ == "__main__":
    unittest.main()
