"""Share-link renderer.

Turns a UserAccess (the neutral model) into the three standard share
links that v2rayNG, Hiddify, Streisand and friends import:

    vless://     VLESS + REALITY (the paved road)
    hysteria2:// Hysteria2      (the dirt road)
    tuic://      TUIC           (the second dirt road)

Every link points at the segment's EDGE endpoint — the only address a
config ever contains (design: the node stays invisible; the edge is
cheap, blank and replaceable).

Every link's #fragment is the config's display name (stage 6.6):
brand + protocol + the user's short code, from the model's
display_name() — so apps show "J4M · VLESS · K7X2", never a raw token.

The function is named after the engine whose server side will terminate
these protocols first (sing-box, decision 4.8), but the links themselves
are the cross-client standard format, not sing-box JSON.
"""

from urllib.parse import quote

from .model import (
    PROTOCOL_HYSTERIA2,
    PROTOCOL_TUIC,
    PROTOCOL_VLESS,
    UserAccess,
)


def _hostport(host, port):
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{host}:{port}"


def vless_link(access: UserAccess) -> str:
    r = access.reality
    e = access.edge
    params = [
        "encryption=none",
        "security=reality",
        f"sni={quote(r.server_name, safe='')}",
        f"fp={quote(r.fingerprint, safe='')}",
        f"pbk={quote(r.public_key, safe='')}",
        f"sid={quote(r.short_id, safe='')}",
        "type=tcp",
    ]
    # Fix 2: no flow parameter at all unless one is configured —
    # the proven recipe is plain VLESS+REALITY.
    if r.flow:
        params.append(f"flow={quote(r.flow, safe='')}")
    query = "&".join(params)
    return (
        f"vless://{access.vless_uuid}@{_hostport(e.host, e.vless_port)}"
        f"?{query}#{quote(access.display_name(PROTOCOL_VLESS), safe='')}"
    )


def hysteria2_link(access: UserAccess) -> str:
    e = access.edge
    params = [f"sni={quote(e.tls_name(), safe='')}"]
    if e.allow_insecure:
        params.append("insecure=1")
    query = "&".join(params)
    return (
        f"hysteria2://{quote(access.hysteria2_password, safe='')}"
        f"@{_hostport(e.host, e.hysteria2_port)}"
        f"?{query}#{quote(access.display_name(PROTOCOL_HYSTERIA2), safe='')}"
    )


def tuic_link(access: UserAccess) -> str:
    e = access.edge
    params = [
        "congestion_control=bbr",
        "udp_relay_mode=native",
        "alpn=h3",
        f"sni={quote(e.tls_name(), safe='')}",
    ]
    if e.allow_insecure:
        params.append("allow_insecure=1")
    query = "&".join(params)
    return (
        f"tuic://{access.tuic_uuid}:{quote(access.tuic_password, safe='')}"
        f"@{_hostport(e.host, e.tuic_port)}"
        f"?{query}#{quote(access.display_name(PROTOCOL_TUIC), safe='')}"
    )


_RENDERERS = {
    PROTOCOL_VLESS: vless_link,
    PROTOCOL_HYSTERIA2: hysteria2_link,
    PROTOCOL_TUIC: tuic_link,
}


def render_links(access: UserAccess) -> list:
    """One share link per enabled protocol, in canonical order."""
    return [
        _RENDERERS[p](access) for p in access.protocols if p in _RENDERERS
    ]


def render_bundle(access: UserAccess) -> str:
    """The links as one newline-joined bundle (what a subscription
    serves, base64-encoded, and what client apps import)."""
    return "\n".join(render_links(access))
