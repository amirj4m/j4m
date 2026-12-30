"""Clash / mihomo subscription renderer (stage 6, multi-format output).

Turns a UserAccess into a complete mihomo (Clash Meta) YAML profile:
one proxy per served protocol, one select group holding them, and a
single MATCH rule through the group. Rendered by hand — the project
is standard-library only, and this profile needs no YAML features
beyond scalars, flat maps and lists.

Like every client rendering, it contains only the segment's EDGE
endpoint — never a node address — and only the protocols the node's
current engine serves (the caller sets access.protocols).
"""

import json
import re

from .model import (
    PROTOCOL_HYSTERIA2,
    PROTOCOL_TUIC,
    PROTOCOL_VLESS,
    UserAccess,
)

_PLAIN_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-/]*$")


def _scalar(value):
    """A YAML scalar for a string: plain when provably safe, otherwise
    a double-quoted scalar (JSON string syntax is valid YAML here)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if _PLAIN_SAFE.match(value):
        return value
    return json.dumps(value)


def _vless_proxy(access: UserAccess, name: str) -> list:
    r = access.reality
    e = access.edge
    lines = [
        f"  - name: {_scalar(name)}",
        "    type: vless",
        f"    server: {_scalar(e.host)}",
        f"    port: {e.vless_port}",
        f"    uuid: {_scalar(access.vless_uuid)}",
        "    network: tcp",
        "    tls: true",
        "    udp: true",
    ]
    # Fix 2: no flow line unless a flow is configured.
    if r.flow:
        lines.append(f"    flow: {_scalar(r.flow)}")
    lines += [
        f"    servername: {_scalar(r.server_name)}",
        "    reality-opts:",
        f"      public-key: {_scalar(r.public_key)}",
        f"      short-id: {_scalar(r.short_id)}",
        f"    client-fingerprint: {_scalar(r.fingerprint)}",
    ]
    return lines


def _hysteria2_proxy(access: UserAccess, name: str) -> list:
    e = access.edge
    return [
        f"  - name: {_scalar(name)}",
        "    type: hysteria2",
        f"    server: {_scalar(e.host)}",
        f"    port: {e.hysteria2_port}",
        f"    password: {_scalar(access.hysteria2_password)}",
        f"    sni: {_scalar(e.tls_name())}",
        f"    skip-cert-verify: {_scalar(e.allow_insecure)}",
        "    alpn:",
        "      - h3",
    ]


def _tuic_proxy(access: UserAccess, name: str) -> list:
    e = access.edge
    return [
        f"  - name: {_scalar(name)}",
        "    type: tuic",
        f"    server: {_scalar(e.host)}",
        f"    port: {e.tuic_port}",
        f"    uuid: {_scalar(access.tuic_uuid)}",
        f"    password: {_scalar(access.tuic_password)}",
        f"    sni: {_scalar(e.tls_name())}",
        "    alpn:",
        "      - h3",
        "    congestion-controller: bbr",
        "    udp-relay-mode: native",
        f"    skip-cert-verify: {_scalar(e.allow_insecure)}",
    ]


_BUILDERS = {
    PROTOCOL_VLESS: _vless_proxy,
    PROTOCOL_HYSTERIA2: _hysteria2_proxy,
    PROTOCOL_TUIC: _tuic_proxy,
}


def render_clash_yaml(access: UserAccess) -> str:
    """The mihomo profile as YAML text."""
    names = []
    lines = [
        "mixed-port: 7890",
        "allow-lan: false",
        "mode: rule",
        "log-level: info",
        "proxies:",
    ]
    for protocol in access.protocols:
        builder = _BUILDERS.get(protocol)
        if builder is None:
            continue
        name = access.display_name(protocol)
        names.append(name)
        lines.extend(builder(access, name))
    lines += [
        "proxy-groups:",
        f"  - name: {_scalar(access.label)}",
        "    type: select",
        "    proxies:",
    ]
    lines += [f"      - {_scalar(n)}" for n in names]
    lines += [
        "      - DIRECT",
        "rules:",
        f"  - MATCH,{access.label}",
    ]
    return "\n".join(lines) + "\n"
