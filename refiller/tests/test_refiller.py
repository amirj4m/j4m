#!/usr/bin/env python3
"""Tests for the standby refiller's decision logic.

The daemon's judgement — when a missing standby is a refill, and
when restraint says wait — is exercised here with fakes for the
fleet feed, the provider and the executor, and a clock the tests
move by hand. No network, no SSH, no provider account:
    python3 -m unittest refiller.tests.test_refiller -v
"""

import importlib.util
import os
import unittest

REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MODULE_PATH = os.path.join(REPO_ROOT, "refiller", "j4m_refiller.py")

spec = importlib.util.spec_from_file_location("j4m_refiller", MODULE_PATH)
refiller = importlib.util.module_from_spec(spec)
spec.loader.exec_module(refiller)


def edge(name, segment, role, alive=True, status="active"):
    return {"name": name, "segment": segment, "role": role,
            "status": status, "alive": alive,
            "last_target_ok": True if alive else None}


def fleet(edges, assignments=None):
    if assignments is None:
        assignments = {}
        for e in edges:
            if e["role"] == "active":
                assignments[e["segment"]] = e["name"]
    return {"edges": edges, "assignments": assignments, "events": []}


HEALTHY = fleet([
    edge("zurich-1", "green", "active"),
    edge("frankfurt-1", "green", "standby"),
])
CONSUMED = fleet([edge("frankfurt-1", "green", "active")])
DEAD_STANDBY = fleet([
    edge("zurich-1", "green", "active"),
    edge("frankfurt-1", "green", "standby", alive=False),
])


class FakeFeed:
    def __init__(self, view):
        self.view = view

    def fetch(self):
        return self.view


class FakeProvider:
    def __init__(self):
        self.created = []

    def list_droplets(self):
        return [{"name": "web-02"}, {"name": "web-03"}]

    def create_droplet(self, payload):
        self.created.append(payload)
        return 201, {"droplet": {"id": 4242}}

    def get_droplet(self, droplet_id):
        return {"status": "active",
                "networks": {"v4": [
                    {"type": "public",
                     "ip_address": "new-edge.example"}]}}


class FakeExecutor:
    def __init__(self):
        self.calls = []

    def add_core_ufw(self, ip):
        self.calls.append(("ufw", ip))

    def fetch_edge_token(self):
        self.calls.append(("token",))
        return "/nonexistent/staging/edge-token"

    def shred(self, path):
        self.calls.append(("shred", path))

    def provision(self, ip, edge_name, token_path):
        self.calls.append(("provision", ip, edge_name))

    def register(self, edge_name, ip, segment):
        self.calls.append(("register", edge_name, ip, segment))

    def verify(self, edge_name):
        self.calls.append(("verify", edge_name))
        return True


class FakeClock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def make_refiller(view, enabled=True, clock=None):
    config = refiller.Config(env_file=None, environ={
        "J4M_REFILLER_ENABLED": "1" if enabled else "0",
        "DIGITALOCEAN_TOKEN": "test-token",
        "J4M_REFILLER_DO_KEY_IDS": "11,22,33,44",
        "J4M_REFILLER_CORE_PUBLIC_HOST": "core.example",
        "J4M_REFILLER_HOME": "",
    })
    config.state_path = None  # in-memory only
    store = refiller.StateStore(None)
    lines = []
    provider = FakeProvider()
    executor = FakeExecutor()
    daemon = refiller.Refiller(
        config, FakeFeed(view), provider, executor, store,
        lines.append, clock=clock or FakeClock())
    return daemon, provider, executor, lines


def run_missing_cycle(daemon, clock):
    """One cycle that notices the missing standby, then enough
    elapsed time that the next cycle is past the grace window."""
    daemon.run_cycle()
    clock.advance(daemon.config.grace_seconds + 1)
    daemon.run_cycle()


class DecisionTests(unittest.TestCase):

    def test_live_standby_means_no_refill(self):
        daemon, provider, executor, lines = make_refiller(HEALTHY)
        daemon.run_cycle()
        self.assertEqual(provider.created, [])
        self.assertEqual(executor.calls, [])
        self.assertTrue(any("no refill needed" in line
                            for line in lines))

    def test_unknown_segment_is_not_considered(self):
        # Yellow has no edges and no assignment: it rides on green's
        # edge by design and must never trigger a refill of its own.
        daemon, provider, executor, lines = make_refiller(HEALTHY)
        daemon.run_cycle()
        self.assertFalse(any("yellow" in line for line in lines))

    def test_standby_consumed_by_rotation_is_refilled(self):
        clock = FakeClock()
        daemon, provider, executor, lines = make_refiller(
            CONSUMED, clock=clock)
        run_missing_cycle(daemon, clock)
        self.assertEqual(len(provider.created), 1)
        payload = provider.created[0]
        self.assertEqual(payload["name"], "web-04")
        self.assertEqual(payload["region"], "fra1")
        kinds = [call[0] for call in executor.calls]
        self.assertEqual(
            kinds, ["ufw", "token", "provision", "shred",
                    "register", "verify"])
        register = [c for c in executor.calls if c[0] == "register"][0]
        self.assertEqual(register[1], "frankfurt-2")
        self.assertEqual(register[3], "green")
        self.assertTrue(any("OK — frankfurt-2" in line
                            for line in lines))

    def test_dead_standby_is_refilled(self):
        clock = FakeClock()
        daemon, provider, executor, lines = make_refiller(
            DEAD_STANDBY, clock=clock)
        run_missing_cycle(daemon, clock)
        self.assertEqual(len(provider.created), 1)

    def test_grace_window_holds_the_first_cycle(self):
        clock = FakeClock()
        daemon, provider, executor, lines = make_refiller(
            CONSUMED, clock=clock)
        daemon.run_cycle()
        clock.advance(daemon.config.grace_seconds - 1)
        daemon.run_cycle()
        self.assertEqual(provider.created, [])
        self.assertTrue(any("grace" in line for line in lines))

    def test_cooldown_blocks_a_second_refill(self):
        clock = FakeClock()
        daemon, provider, executor, lines = make_refiller(
            CONSUMED, clock=clock)
        run_missing_cycle(daemon, clock)
        self.assertEqual(len(provider.created), 1)
        # The standby is somehow still missing an hour later: the
        # segment cooldown (6h) must hold the second attempt.
        clock.advance(3600)
        daemon.run_cycle()
        self.assertEqual(len(provider.created), 1)
        self.assertTrue(any("cooldown" in line for line in lines))

    def test_daily_cap_blocks_a_third_refill(self):
        clock = FakeClock()
        daemon, provider, executor, lines = make_refiller(
            CONSUMED, clock=clock)
        now = clock.now
        daemon.store.data["refill_history"] = [now - 100, now - 200]
        daemon.store.segment("green")["missing_since"] = (
            now - daemon.config.grace_seconds - 10)
        daemon.run_cycle()
        self.assertEqual(provider.created, [])
        self.assertTrue(any("daily cap" in line for line in lines))

    def test_kill_switch_off_is_detect_only(self):
        clock = FakeClock()
        daemon, provider, executor, lines = make_refiller(
            CONSUMED, enabled=False, clock=clock)
        run_missing_cycle(daemon, clock)
        self.assertEqual(provider.created, [])
        self.assertEqual(executor.calls, [])
        self.assertTrue(any("WOULD refill" in line for line in lines))
        # Detect mode must not consume the cooldown or the cap.
        self.assertEqual(daemon.store.data["refill_history"], [])
        self.assertIsNone(
            daemon.store.segment("green")["last_refill_started"])

    def test_failed_refill_still_consumes_the_cooldown(self):
        clock = FakeClock()
        daemon, provider, executor, lines = make_refiller(
            CONSUMED, clock=clock)
        executor.verify = lambda name: False
        run_missing_cycle(daemon, clock)
        self.assertTrue(any("FAILED" in line for line in lines))
        clock.advance(3600)
        daemon.run_cycle()
        self.assertEqual(len(provider.created), 1)
        self.assertTrue(any("cooldown" in line for line in lines))


class NamingTests(unittest.TestCase):

    def test_next_web_name(self):
        droplets = [{"name": "web-02"}, {"name": "web-03"},
                    {"name": "unrelated"}]
        self.assertEqual(refiller.next_web_name(droplets), "web-04")
        self.assertEqual(refiller.next_web_name([]), "web-01")

    def test_next_edge_name(self):
        edges = [{"name": "frankfurt-1"}, {"name": "zurich-1"}]
        self.assertEqual(
            refiller.next_edge_name(edges, "frankfurt"), "frankfurt-2")
        self.assertEqual(
            refiller.next_edge_name(edges, "amsterdam"), "amsterdam-1")


if __name__ == "__main__":
    unittest.main()
