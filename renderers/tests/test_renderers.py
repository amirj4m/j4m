#!/usr/bin/env python3
"""Unit tests for the neutral model and the share-link renderer.

All values are placeholders: a documentation hostname and throwaway
test credentials, generated for these tests only — never real secrets.
Standard library only:  python3 -m unittest renderers.tests.test_renderers -v
"""

import json
import os
import sys
import unittest
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(
    0,
    os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ),
)

from renderers.clash import render_clash_yaml
from renderers.model import (
    ENGINE_PROTOCOLS,
    EdgeEndpoint,
    RealityParams,
    UserAccess,
    WsParams,
)
from renderers.singbox_client import render_singbox_client
from renderers.singbox_links import render_bundle, render_links, vless_ws_link
from renderers.xray_server import render_xray_server_config

EDGE_HOST = "edge1.example.invalid"
VLESS_UUID = "11111111-2222-3333-4444-555555555555"
TUIC_UUID = "66666666-7777-4888-8999-000000000000"
HY2_PW = "test-hy2/pw:with specials"  # specials prove quoting round-trips
TUIC_PW = "test-tuic-pw"
# A format-shaped placeholder (the all-zero key, base64url). Public
# values only — a REALITY private key never appears in this repo.
TEST_PBK = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
TEST_SID = "0123456789abcdef"
SNI = "www.example.com"
# Fix 1 groundwork fixtures: a documentation service domain and a
# format-shaped secret path (test values only, never live ones).
WS_DOMAIN = "svc.example.invalid"
WS_PATH = "/ws-0123456789abcdef0123456789abcdef"


def make_access(**overrides):
    access = UserAccess(
        label="J4M",
        user_code="K7X2",
        vless_uuid=VLESS_UUID,
        hysteria2_password=HY2_PW,
        tuic_uuid=TUIC_UUID,
        tuic_password=TUIC_PW,
        edge=EdgeEndpoint(
            host=EDGE_HOST, vless_port=443, hysteria2_port=443,
            tuic_port=8443,
        ),
        reality=RealityParams(
            public_key=TEST_PBK, short_id=TEST_SID, server_name=SNI
        ),
    )
    for key, value in overrides.items():
        object.__setattr__(access, key, value)
    return access


def parse(link):
    parts = urlparse(link)
    return parts, {k: v[0] for k, v in parse_qs(parts.query).items()}


class ShareLinkTest(unittest.TestCase):
    def test_three_links_in_canonical_order(self):
        links = render_links(make_access())
        self.assertEqual(
            [urlparse(link).scheme for link in links],
            ["vless", "hysteria2", "tuic"],
        )

    def test_every_link_points_at_the_edge(self):
        for link in render_links(make_access()):
            parts = urlparse(link)
            self.assertEqual(parts.hostname, EDGE_HOST)

    def test_vless_link_carries_the_full_reality_set(self):
        parts, q = parse(render_links(make_access())[0])
        self.assertEqual(unquote(parts.username), VLESS_UUID)
        self.assertEqual(parts.port, 443)
        self.assertEqual(q["encryption"], "none")
        self.assertEqual(q["security"], "reality")
        self.assertEqual(q["sni"], SNI)
        self.assertEqual(q["fp"], "chrome")
        self.assertEqual(q["pbk"], TEST_PBK)
        self.assertEqual(q["sid"], TEST_SID)
        self.assertEqual(q["type"], "tcp")
        # Fix 2 (30 Dec 2026): no flow parameter at all — the
        # proven recipe is plain VLESS+REALITY, no Vision.
        self.assertNotIn("flow", q)
        self.assertEqual(unquote(parts.fragment), "J4M · VLESS · K7X2")

    def test_hysteria2_link(self):
        parts, q = parse(render_links(make_access())[1])
        self.assertEqual(unquote(parts.username), HY2_PW)
        self.assertEqual(parts.port, 443)
        self.assertEqual(q["sni"], EDGE_HOST)  # TLS name defaults to host
        self.assertNotIn("insecure", q)
        self.assertEqual(
            unquote(parts.fragment), "J4M · HYSTERIA2 · K7X2"
        )

    def test_hysteria2_link_marks_insecure_only_when_asked(self):
        edge = EdgeEndpoint(host=EDGE_HOST, allow_insecure=True)
        _, q = parse(render_links(make_access(edge=edge))[1])
        self.assertEqual(q["insecure"], "1")

    def test_tuic_link(self):
        parts, q = parse(render_links(make_access())[2])
        self.assertEqual(unquote(parts.username), TUIC_UUID)
        self.assertEqual(unquote(parts.password), TUIC_PW)
        self.assertEqual(parts.port, 8443)
        self.assertEqual(q["congestion_control"], "bbr")
        self.assertEqual(q["udp_relay_mode"], "native")
        self.assertEqual(q["alpn"], "h3")
        self.assertEqual(q["sni"], EDGE_HOST)
        self.assertEqual(unquote(parts.fragment), "J4M · TUIC · K7X2")

    def test_all_links_share_one_code_and_carry_no_real_name(self):
        # Stage 6.6: one user, one code, on all three configs — and
        # the pattern is brand + protocol + code, nothing personal.
        access = make_access()
        fragments = [
            unquote(urlparse(link).fragment)
            for link in render_links(access)
        ]
        self.assertEqual(
            fragments,
            [
                "J4M · VLESS · K7X2",
                "J4M · HYSTERIA2 · K7X2",
                "J4M · TUIC · K7X2",
            ],
        )
        # A different user's code changes every name, and only there.
        other = make_access(user_code="M4ZD9")
        other_fragments = [
            unquote(urlparse(link).fragment)
            for link in render_links(other)
        ]
        for mine, theirs in zip(fragments, other_fragments):
            self.assertNotEqual(mine, theirs)
            self.assertTrue(theirs.endswith("M4ZD9"))

    def test_enabled_protocols_are_respected(self):
        links = render_links(make_access(protocols=("vless",)))
        self.assertEqual(len(links), 1)
        self.assertTrue(links[0].startswith("vless://"))

    def test_bundle_is_newline_joined_links(self):
        access = make_access()
        self.assertEqual(
            render_bundle(access).split("\n"), render_links(access)
        )


class EngineProtocolSetsTest(unittest.TestCase):
    def test_singbox_serves_all_three_xray_only_vless(self):
        # The documented asymmetry: xray-core has no Hysteria2/TUIC.
        self.assertEqual(
            ENGINE_PROTOCOLS["singbox"], ("vless", "hysteria2", "tuic")
        )
        self.assertEqual(ENGINE_PROTOCOLS["xray"], ("vless",))


class XrayServerRendererTest(unittest.TestCase):
    def test_vless_reality_inbound_with_same_identities(self):
        users = [
            {"user_code": "TSTC1", "vless_uuid": VLESS_UUID,
             "hysteria2_password": HY2_PW,
             "tuic_uuid": TUIC_UUID, "tuic_password": TUIC_PW},
        ]
        cfg = render_xray_server_config(
            users,
            {"vless_port": 10443, "hysteria2_port": 10443,
             "tuic_port": 10843},
            {"server_name": SNI, "short_id": TEST_SID},
            "test-private-key-placeholder",
        )
        # One inbound only: xray serves no UDP legs.
        self.assertEqual(len(cfg["inbounds"]), 1)
        inbound = cfg["inbounds"][0]
        self.assertEqual(inbound["protocol"], "vless")
        self.assertEqual(inbound["port"], 10443)
        clients = inbound["settings"]["clients"]
        self.assertEqual([c["id"] for c in clients], [VLESS_UUID])
        # Fix 2: the server must not expect a flow either.
        self.assertNotIn("flow", clients[0])
        # The user code rides as the xray email: the per-user key
        # its stats and logs know (never a real name or address).
        self.assertEqual(clients[0]["email"], "TSTC1")
        reality = inbound["streamSettings"]["realitySettings"]
        self.assertEqual(reality["privateKey"],
                         "test-private-key-placeholder")
        self.assertEqual(reality["shortIds"], [TEST_SID])
        self.assertEqual(reality["serverNames"], [SNI])
        self.assertEqual(reality["dest"], f"{SNI}:443")
        # The UDP credentials are not xray's business and appear nowhere.
        blob = json.dumps(cfg)
        self.assertNotIn(HY2_PW, blob)
        self.assertNotIn(TUIC_UUID, blob)


class SingboxClientRendererTest(unittest.TestCase):
    def test_complete_client_config_all_protocols(self):
        cfg = render_singbox_client(make_access())
        self.assertEqual(cfg["inbounds"][0]["type"], "mixed")
        by_type = {
            o["type"]: o for o in cfg["outbounds"] if o["type"] != "selector"
        }
        self.assertEqual(
            set(by_type), {"vless", "hysteria2", "tuic", "direct"}
        )
        vless = by_type["vless"]
        self.assertEqual(vless["server"], EDGE_HOST)
        self.assertEqual(vless["server_port"], 443)
        self.assertEqual(vless["uuid"], VLESS_UUID)
        self.assertNotIn("flow", vless)  # fix 2: no Vision
        self.assertEqual(
            vless["tls"]["reality"]["public_key"], TEST_PBK
        )
        selector = cfg["outbounds"][0]
        self.assertEqual(selector["type"], "selector")
        # Stage 6.6: outbound tags are the display names — the same
        # strings the share links carry as fragments.
        self.assertEqual(
            set(selector["outbounds"]),
            {
                "J4M · VLESS · K7X2",
                "J4M · HYSTERIA2 · K7X2",
                "J4M · TUIC · K7X2",
            },
        )
        self.assertEqual(cfg["route"]["final"], "proxy")
        # Round-trips as JSON (what the core serves).
        json.dumps(cfg)

    def test_client_config_respects_engine_protocol_set(self):
        cfg = render_singbox_client(make_access(protocols=("vless",)))
        types = {o["type"] for o in cfg["outbounds"]}
        self.assertNotIn("hysteria2", types)
        self.assertNotIn("tuic", types)
        self.assertIn("vless", types)


class ClashRendererTest(unittest.TestCase):
    def test_yaml_carries_edge_endpoint_and_credentials(self):
        text = render_clash_yaml(make_access())
        self.assertNotIn("\t", text)  # YAML forbids tabs
        self.assertIn(f"server: {EDGE_HOST}", text)
        self.assertIn(f"uuid: {VLESS_UUID}", text)
        self.assertIn(f"uuid: {TUIC_UUID}", text)
        self.assertIn(f"public-key: {TEST_PBK}", text)
        self.assertIn(f"short-id: {TEST_SID}", text)
        self.assertIn("type: vless", text)
        self.assertIn("type: hysteria2", text)
        self.assertIn("type: tuic", text)
        self.assertNotIn("flow:", text)  # fix 2: no Vision
        self.assertIn("MATCH,J4M", text)
        # Every line is a plausible YAML line: key, list item or blank.
        for line in text.splitlines():
            stripped = line.strip()
            if stripped:
                self.assertTrue(
                    stripped.startswith("-") or ":" in stripped,
                    f"suspicious YAML line: {line!r}",
                )

    def test_yaml_respects_engine_protocol_set(self):
        text = render_clash_yaml(make_access(protocols=("vless",)))
        self.assertIn("type: vless", text)
        self.assertNotIn("hysteria2", text)
        self.assertNotIn("tuic", text)

    def test_yaml_proxy_names_are_the_display_names(self):
        # Stage 6.6: each proxy's name is the display name (the YAML
        # renderer double-quotes it — it contains spaces and "·" —
        # which is exactly json.dumps' output), and the select group
        # references those same names.
        text = render_clash_yaml(make_access())
        for name in (
            "J4M · VLESS · K7X2",
            "J4M · HYSTERIA2 · K7X2",
            "J4M · TUIC · K7X2",
        ):
            self.assertIn(f"- name: {json.dumps(name)}", text)
            self.assertIn(f"- {json.dumps(name)}", text)  # in the group


class WsShapeTest(unittest.TestCase):
    """Fix 1 groundwork: the VLESS+WS+TLS second wire shape."""

    def make_ws_access(self, **overrides):
        base = dict(
            ws=WsParams(domain=WS_DOMAIN, path=WS_PATH, port=8443)
        )
        base.update(overrides)
        return make_access(**base)

    def test_no_ws_by_default(self):
        # The shape does not exist until the operator arms it.
        self.assertIsNone(vless_ws_link(make_access()))
        self.assertEqual(len(render_links(make_access())), 3)

    def test_ws_link_shape(self):
        parts, q = parse(vless_ws_link(self.make_ws_access()))
        self.assertEqual(parts.scheme, "vless")
        self.assertEqual(unquote(parts.username), VLESS_UUID)
        self.assertEqual(parts.hostname, WS_DOMAIN)
        self.assertEqual(parts.port, 8443)
        self.assertEqual(q["encryption"], "none")
        self.assertEqual(q["security"], "tls")
        self.assertEqual(q["type"], "ws")
        self.assertEqual(q["host"], WS_DOMAIN)
        self.assertEqual(q["sni"], WS_DOMAIN)
        self.assertEqual(q["path"], WS_PATH)
        self.assertEqual(q["fp"], "chrome")
        # No REALITY parameters ride the TLS shape.
        self.assertNotIn("pbk", q)
        self.assertNotIn("flow", q)
        self.assertEqual(
            unquote(parts.fragment), "J4M · VLESS WS · K7X2"
        )

    def test_ws_link_rides_right_after_the_plain_vless_link(self):
        links = render_links(self.make_ws_access())
        self.assertEqual(len(links), 4)
        self.assertEqual(links[1], vless_ws_link(self.make_ws_access()))
        # …and under the one-link xray protocol set it is the
        # second of exactly two.
        links = render_links(
            self.make_ws_access(protocols=("vless",))
        )
        self.assertEqual(len(links), 2)

    def test_incomplete_ws_renders_nothing(self):
        for ws in (
            WsParams(domain="", path=WS_PATH),
            WsParams(domain=WS_DOMAIN, path=""),
        ):
            self.assertIsNone(vless_ws_link(make_access(ws=ws)))

    def test_xray_ws_inbound_only_when_asked(self):
        users = [
            {"user_code": "TSTC1", "vless_uuid": VLESS_UUID},
        ]
        listen = {"vless_port": 10443, "hysteria2_port": 10443,
                  "tuic_port": 10843}
        reality = {"server_name": SNI, "short_id": TEST_SID}
        plain = render_xray_server_config(
            users, listen, reality, "test-private-key-placeholder"
        )
        self.assertEqual(len(plain["inbounds"]), 1)
        cfg = render_xray_server_config(
            users,
            listen,
            reality,
            "test-private-key-placeholder",
            ws={
                "port": 8443,
                "path": WS_PATH,
                "server_name": WS_DOMAIN,
                "cert_file": "/test/cert.pem",
                "key_file": "/test/key.pem",
            },
        )
        self.assertEqual(len(cfg["inbounds"]), 2)
        ws_in = cfg["inbounds"][1]
        self.assertEqual(ws_in["port"], 8443)
        self.assertEqual(ws_in["protocol"], "vless")
        clients = ws_in["settings"]["clients"]
        self.assertEqual([c["id"] for c in clients], [VLESS_UUID])
        self.assertNotIn("flow", clients[0])
        stream = ws_in["streamSettings"]
        self.assertEqual(stream["network"], "ws")
        self.assertEqual(stream["security"], "tls")
        self.assertEqual(stream["wsSettings"]["path"], WS_PATH)
        self.assertEqual(
            stream["wsSettings"]["headers"]["Host"], WS_DOMAIN
        )
        certs = stream["tlsSettings"]["certificates"]
        self.assertEqual(certs[0]["certificateFile"], "/test/cert.pem")
        self.assertEqual(certs[0]["keyFile"], "/test/key.pem")
        json.dumps(cfg)  # round-trips


class DisplayNameConsistencyTest(unittest.TestCase):
    def test_link_json_and_yaml_names_match(self):
        # One user, three formats, one set of names (stage 6.6).
        access = make_access()
        link_names = {
            unquote(urlparse(link).fragment)
            for link in render_links(access)
        }
        cfg = render_singbox_client(access)
        json_names = {
            o["tag"]
            for o in cfg["outbounds"]
            if o["type"] in ("vless", "hysteria2", "tuic")
        }
        self.assertEqual(link_names, json_names)
        yaml_text = render_clash_yaml(access)
        for name in link_names:
            self.assertIn(json.dumps(name), yaml_text)


if __name__ == "__main__":
    unittest.main()
