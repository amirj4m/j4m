#!/usr/bin/env python3
"""Tests for the node agent's pure helpers (stage 7: the engine
version the heartbeat reports to the core's update watchman).

    python3 -m unittest node_agent.tests.test_agent -v
"""

import os
import sys
import unittest

REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.join(REPO_ROOT, "node_agent"))

import j4m_node_agent as agent  # noqa: E402


class EngineVersionParseTest(unittest.TestCase):
    def test_singbox_banner(self):
        out = "sing-box version 1.14.12\n\ngo version go1.25.5 linux/amd64"
        self.assertEqual(agent.parse_engine_version(out), "1.14.12")

    def test_xray_banner(self):
        out = "Xray 26.12.22 (Xray, Penetrates Everything.) Custom (go1.25.5 linux/amd64)"
        self.assertEqual(agent.parse_engine_version(out), "26.12.22")

    def test_garbage_is_unknown_not_a_crash(self):
        self.assertIsNone(agent.parse_engine_version(""))
        self.assertIsNone(agent.parse_engine_version(None))
        self.assertIsNone(agent.parse_engine_version("no numbers here"))


if __name__ == "__main__":
    unittest.main()
