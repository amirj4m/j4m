"""sing-box client config renderer (stage 6, multi-format output).

Turns a UserAccess into a complete sing-box client configuration —
the JSON a user imports into sing-box-based apps (Hiddify, Streisand,
nekoray and friends) instead of, or alongside, the share-link bundle:
one local mixed inbound, one outbound per served protocol behind a
selector, and a route that sends everything through the selector.

Like every client rendering, it contains only the segment's EDGE
endpoint — never a node address — and only the protocols the node's
current engine serves (the caller sets access.protocols).
"""

import json

from .model import (
    PROTOCOL_HYSTERIA2,
    PROTOCOL_TUIC,
    PROTOCOL_VLESS,
    UserAccess,
)

MIXED_PORT = 2080


def _vless_outbound(access: UserAccess) -> dict:
    r = access.reality
    e = access.edge
    outbound = {
        "type": "vless",
        "tag": access.display_name(PROTOCOL_VLESS),
        "server": e.host,
        "server_port": e.vless_port,
        "uuid": access.vless_uuid,
        "tls": {
            "enabled": True,
            "server_name": r.server_name,
            "utls": {"enabled": True, "fingerprint": r.fingerprint},
            "reality": {
                "enabled": True,
                "public_key": r.public_key,
                "short_id": r.short_id,
            },
        },
    }
    # Fix 2: the flow key exists only when a flow is configured.
    if r.flow:
        outbound["flow"] = r.flow
    return outbound


def _hysteria2_outbound(access: UserAccess) -> dict:
    e = access.edge
    return {
        "type": "hysteria2",
        "tag": access.display_name(PROTOCOL_HYSTERIA2),
        "server": e.host,
        "server_port": e.hysteria2_port,
        "password": access.hysteria2_password,
        "tls": {
            "enabled": True,
            "server_name": e.tls_name(),
            "insecure": e.allow_insecure,
            "alpn": ["h3"],
        },
    }


def _tuic_outbound(access: UserAccess) -> dict:
    e = access.edge
    return {
        "type": "tuic",
        "tag": access.display_name(PROTOCOL_TUIC),
        "server": e.host,
        "server_port": e.tuic_port,
        "uuid": access.tuic_uuid,
        "password": access.tuic_password,
        "congestion_control": "bbr",
        "udp_relay_mode": "native",
        "tls": {
            "enabled": True,
            "server_name": e.tls_name(),
            "insecure": e.allow_insecure,
            "alpn": ["h3"],
        },
    }


_BUILDERS = {
    PROTOCOL_VLESS: _vless_outbound,
    PROTOCOL_HYSTERIA2: _hysteria2_outbound,
    PROTOCOL_TUIC: _tuic_outbound,
}


def render_singbox_client(access: UserAccess) -> dict:
    """The client config as a dict (JSON-serialisable)."""
    outbounds = [
        _BUILDERS[p](access) for p in access.protocols if p in _BUILDERS
    ]
    tags = [o["tag"] for o in outbounds]
    return {
        "log": {"level": "info", "timestamp": True},
        "inbounds": [
            {
                "type": "mixed",
                "tag": "mixed-in",
                "listen": "127.0.0.1",
                "listen_port": MIXED_PORT,
            }
        ],
        "outbounds": [
            {
                "type": "selector",
                "tag": "proxy",
                "outbounds": tags,
                "default": tags[0] if tags else "direct",
            },
            *outbounds,
            {"type": "direct", "tag": "direct"},
        ],
        "route": {"final": "proxy"},
    }


def render_singbox_client_json(access: UserAccess) -> str:
    return json.dumps(render_singbox_client(access), indent=2)
