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


# Placeholder node-config fixtures (documentation values only).
NODE_CFG = {
    "edge": {
        "host": "edge1.example.invalid",
        "vless_port": 443,
        "hysteria2_port": 443,
        "tuic_port": 8443,
        "tls_server_name": "edge1.example.invalid",
    },
    "listen": {"vless_port": 10443, "hysteria2_port": 10443,
               "tuic_port": 10843},
    "reality": {"server_name": "www.apple.com",
                "short_id": "0123456789abcdef"},
    "users": [
        {"user_code": "TSTC1",
         "vless_uuid": "11111111-2222-3333-4444-555555555555",
         "hysteria2_password": "test-hy2-pw",
         "tuic_uuid": "66666666-7777-4888-8999-000000000000",
         "tuic_password": "test-tuic-pw"},
    ],
}
WS_BLOCK = {
    "enabled": True,
    "port": 8443,
    "server_name": "svc.example.invalid",
    "path": "/ws-0123456789abcdef0123456789abcdef",
}


class SingboxRenderTest(unittest.TestCase):
    def render(self, cfg):
        return agent.render_singbox_config(
            cfg, "test-reality-private-key", "/test/cert.pem",
            "/test/key.pem",
            ws=agent.ws_block(cfg, "/test/ws-cert.pem",
                              "/test/ws-key.pem"),
        )

    def test_vless_users_carry_no_flow(self):
        # Fix 2: the server must not expect xtls-rprx-vision.
        cfg = self.render(dict(NODE_CFG))
        vless = cfg["inbounds"][0]
        self.assertEqual(vless["type"], "vless")
        self.assertNotIn("flow", vless["users"][0])

    def test_no_ws_inbound_by_default(self):
        cfg = self.render(dict(NODE_CFG))
        self.assertEqual(len(cfg["inbounds"]), 3)

    def test_ws_inbound_when_the_core_arms_it(self):
        cfg = self.render(dict(NODE_CFG, ws=dict(WS_BLOCK)))
        self.assertEqual(len(cfg["inbounds"]), 4)
        ws_in = cfg["inbounds"][3]
        self.assertEqual(ws_in["tag"], "vless-ws-in")
        self.assertEqual(ws_in["listen_port"], 8443)
        self.assertEqual(ws_in["transport"]["type"], "ws")
        self.assertEqual(ws_in["transport"]["path"], WS_BLOCK["path"])
        self.assertEqual(
            ws_in["transport"]["headers"]["Host"], WS_BLOCK["server_name"]
        )
        self.assertEqual(
            ws_in["tls"]["certificate_path"], "/test/ws-cert.pem"
        )
        self.assertNotIn("flow", ws_in["users"][0])


class WsBlockTest(unittest.TestCase):
    def test_off_or_incomplete_means_no_block(self):
        self.assertIsNone(agent.ws_block({}, "/c", "/k"))
        self.assertIsNone(
            agent.ws_block({"ws": {"enabled": False}}, "/c", "/k")
        )
        self.assertIsNone(
            agent.ws_block(
                {"ws": dict(WS_BLOCK, path="")}, "/c", "/k"
            )
        )
        self.assertIsNone(
            agent.ws_block({"ws": dict(WS_BLOCK)}, "", "")
        )

    def test_block_carries_core_values_and_local_cert_paths(self):
        block = agent.ws_block(
            {"ws": dict(WS_BLOCK)}, "/local/cert.pem", "/local/key.pem"
        )
        self.assertEqual(block["port"], 8443)
        self.assertEqual(block["path"], WS_BLOCK["path"])
        self.assertEqual(block["server_name"], WS_BLOCK["server_name"])
        self.assertEqual(block["cert_file"], "/local/cert.pem")

    def test_xray_render_for_engine_with_ws(self):
        cfg = dict(NODE_CFG, ws=dict(WS_BLOCK))
        out = agent.render_for_engine(
            "xray", cfg, "test-reality-private-key", "/test/cert.pem",
            "/test/key.pem", "/test/ws-cert.pem", "/test/ws-key.pem",
        )
        self.assertEqual(len(out["inbounds"]), 2)
        self.assertEqual(out["inbounds"][1]["tag"], "vless-ws-in")


if __name__ == "__main__":
    unittest.main()
