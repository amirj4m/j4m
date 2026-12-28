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
    flow: str = "xtls-rprx-vision"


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
    protocols: tuple = field(default=ALL_PROTOCOLS)

    def enabled(self, protocol):
        return protocol in self.protocols
