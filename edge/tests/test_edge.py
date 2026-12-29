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
