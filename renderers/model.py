"""The neutral access model.

One user's access, described abstractly: who the user is (per-protocol
credentials), where clients connect (the segment's EDGE endpoint — never
a node address; by design a config only ever contains edge addresses),
and which protocols are enabled for this user.

Nothing in here is engine-specific: no sing-box JSON, no xray JSON. An
engine renderer (stage 6 will add xray's) and the share-link renderer
both consume this same model, so switching engines never changes what
the core stores or serves.
"""

from dataclasses import dataclass, field

PROTOCOL_VLESS = "vless"
PROTOCOL_HYSTERIA2 = "hysteria2"
PROTOCOL_TUIC = "tuic"
ALL_PROTOCOLS = (PROTOCOL_VLESS, PROTOCOL_HYSTERIA2, PROTOCOL_TUIC)

# Engine protocol sets (stage 6). The core is engine-independent, but
# the engines are not protocol-identical: sing-box serves all three of
# our protocols, while xray-core serves VLESS+REALITY only — it has no
# Hysteria2 and no TUIC. That asymmetry is exactly why sing-box is the
# front engine and xray the hot spare (decisions 4.8/4.9): VLESS is
# served by both, so toggling engines never leaves a user with nothing
# — but a node running xray serves a one-link subscription until it
# toggles back. A subscription is always rendered from the CURRENT
# engine's set, never from a wish list.
ENGINE_SINGBOX = "singbox"
ENGINE_XRAY = "xray"
DEFAULT_ENGINE = ENGINE_SINGBOX
ENGINE_PROTOCOLS = {
    ENGINE_SINGBOX: ALL_PROTOCOLS,
    ENGINE_XRAY: (PROTOCOL_VLESS,),
}
ENGINES = tuple(ENGINE_PROTOCOLS)

# Display names (stage 6.6, the owner's decision of 28 Dec 2026):
# every config a user sees is named brand + protocol + the user's
# short code — "J4M · VLESS · K7X2". Readable in every app, the three
# protocols are distinguishable at a glance, one user's configs share
# one code (so a leaked config names its owner by code), and a real
# name never appears. The code itself is minted by the core and
# carried on the model like any other per-user fact.
PROTOCOL_DISPLAY_NAMES = {
    PROTOCOL_VLESS: "VLESS",
    PROTOCOL_HYSTERIA2: "HYSTERIA2",
    PROTOCOL_TUIC: "TUIC",
}
NAME_SEPARATOR = " · "


@dataclass(frozen=True)
class RealityParams:
    """REALITY parameters for the VLESS leg. The public key and short id
    are segment/edge properties (they belong to the server side); the
    private key never appears here — it lives on the node, nowhere else.
    """

    public_key: str
    short_id: str
    server_name: str  # the borrowed SNI the handshake dresses up as
    fingerprint: str = "chrome"
    # No flow (fix 2, 30 Dec 2026): the owner's old family system —
    # the recipe that provably works from Iran — runs plain
    # VLESS+REALITY with NO xtls-rprx-vision, while every failing
    # new-system config carried Vision. The field stays so a flow
    # can be reintroduced by configuration, but the default is
    # empty and every renderer omits the parameter entirely when
    # it is empty (client link, client JSON/YAML, both server
    # renders): an absent flow is the recipe now.
    flow: str = ""


@dataclass(frozen=True)
class WsParams:
    """The second VLESS wire shape (fix 1 groundwork, 30 Dec 2026):
    VLESS over WebSocket inside REAL TLS, on a real service domain
    with a real certificate — the shape the owner's old family
    system proves from Iran, there for the day REALITY is dropped
    wholesale. Present on the model only when the operator has
    enabled it in the core's environment (domain chosen, secret
    path set); None — the default — means the shape does not exist
    for this user and nothing renders it. The domain is a SERVICE
    domain, never the owner's personal one (his standing ruling).
    """

    domain: str  # the service domain clients connect to by name
    path: str  # the secret WebSocket path (operator state, not code)
    port: int = 8443  # the edge-facing port clients connect to
    fingerprint: str = "chrome"


@dataclass(frozen=True)
class EdgeEndpoint:
    """Where clients actually connect: the segment's edge (the cheap,
    blank, replaceable relay). This is the only address a user config
    ever contains."""

    host: str
    vless_port: int = 443
    hysteria2_port: int = 443
    tuic_port: int = 8443
    # TLS name presented by the UDP legs (Hysteria2/TUIC). Defaults to
    # the host itself; set it when the edge's certificate names differ.
    tls_server_name: str = ""
    # True only while the edge serves a self-signed certificate (test
    # deployments). Production edges carry a real certificate.
    allow_insecure: bool = False

    def tls_name(self):
        return self.tls_server_name or self.host


@dataclass(frozen=True)
class UserAccess:
    """Everything one user's config is made of."""

    label: str  # human name shown in client apps, e.g. "J4M"
    vless_uuid: str
    hysteria2_password: str
    tuic_uuid: str
    tuic_password: str
    edge: EdgeEndpoint
    reality: RealityParams
    # The optional WS+TLS second shape for the VLESS leg (fix 1
    # groundwork). None unless the operator enabled it; renderers
    # append the WS link alongside the REALITY one when it is set.
    ws: WsParams | None = None
    protocols: tuple = field(default=ALL_PROTOCOLS)
    # The user's short public code (stage 6.6): stable per user,
    # minted once by the core, meaningless on its own. Empty only for
    # hand-built models in tests written before codes existed.
    user_code: str = ""

    def enabled(self, protocol):
        return protocol in self.protocols

    def display_name(self, protocol):
        """The human name of this user's config for one protocol:
        brand + protocol + user code ("J4M · VLESS · K7X2"). Every
        renderer — link fragment, sing-box tag, Clash proxy name —
        uses this one function, so a user's configs are named
        identically in every format."""
        parts = [
            self.label,
            PROTOCOL_DISPLAY_NAMES.get(protocol, protocol.upper()),
        ]
        if self.user_code:
            parts.append(self.user_code)
        return NAME_SEPARATOR.join(parts)

    def display_name_ws(self):
        """The WS shape's display name: brand + "VLESS WS" + code —
        distinguishable from the REALITY config at a glance in any
        app's list, same naming law as every other config."""
        parts = [self.label, "VLESS WS"]
        if self.user_code:
            parts.append(self.user_code)
        return NAME_SEPARATOR.join(parts)
