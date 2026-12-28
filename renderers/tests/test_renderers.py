#!/usr/bin/env python3
"""Unit tests for the neutral model and the share-link renderer.

All values are placeholders: a documentation hostname and throwaway
test credentials, generated for these tests only — never real secrets.
Standard library only:  python3 -m unittest renderers.tests.test_renderers -v
"""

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

from renderers.model import EdgeEndpoint, RealityParams, UserAccess
from renderers.singbox_links import render_bundle, render_links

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


def make_access(**overrides):
    access = UserAccess(
        label="J4M",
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
        self.assertEqual(q["flow"], "xtls-rprx-vision")
        self.assertEqual(unquote(parts.fragment), "J4M")

    def test_hysteria2_link(self):
        parts, q = parse(render_links(make_access())[1])
        self.assertEqual(unquote(parts.username), HY2_PW)
        self.assertEqual(parts.port, 443)
        self.assertEqual(q["sni"], EDGE_HOST)  # TLS name defaults to host
        self.assertNotIn("insecure", q)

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

    def test_enabled_protocols_are_respected(self):
        links = render_links(make_access(protocols=("vless",)))
        self.assertEqual(len(links), 1)
        self.assertTrue(links[0].startswith("vless://"))

    def test_bundle_is_newline_joined_links(self):
        access = make_access()
        self.assertEqual(
            render_bundle(access).split("\n"), render_links(access)
        )


if __name__ == "__main__":
    unittest.main()
