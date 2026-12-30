"""xray-core server renderer (stage 6).

Turns the same neutral pieces the sing-box server renderer consumes —
the active users' credentials, the node's listen ports and the
segment's REALITY parameters, plus the node-local REALITY private key
— into an xray-core server config.

xray serves VLESS+REALITY natively (REALITY is the XTLS team's own
protocol; xray is its first home), but xray has no Hysteria2 and no
TUIC: the rendered config carries the VLESS inbound only. That is the
documented engine asymmetry (see renderers.model.ENGINE_PROTOCOLS).

User identities are the very same UUIDs the sing-box renderer
installs, so a user's rendered client links work against either
engine — that identity stability is what makes the engine toggle a
toggle and not a rebuild.
"""


def _clients(users):
    return [
        {
            "id": u["vless_uuid"],
            # xray's per-user key is the email; the user code, never
            # a real address or name (same rule as sing-box).
            "email": u["user_code"],
            # No "flow" key (fix 2): the proven recipe is plain
            # VLESS+REALITY; a client entry without a flow accepts
            # flow-less clients, which is what the rendered links
            # now are.
        }
        for u in users
    ]


def render_xray_server_config(users, listen, reality, reality_private_key,
                              ws=None):
    """users: credential dicts as served by the core's /nodes/config
    (only vless_uuid is used). listen: the node's listen-port dict.
    reality: {"server_name", "short_id"}. The private key is passed in
    by the node agent from its local file; it never comes from the
    core and never appears in any client-facing rendering.

    ws (fix 1 groundwork): None, or a dict {"port", "path",
    "server_name", "cert_file", "key_file"} describing the second
    VLESS shape — WebSocket inside real TLS on the service domain.
    The certificate/key are node-local FILES (the paths arrive from
    the agent's own environment); their contents never travel.
    """
    server_name = reality["server_name"]
    inbounds = [
        {
            "tag": "vless-in",
            "listen": "0.0.0.0",
            "port": listen["vless_port"],
            "protocol": "vless",
            "settings": {
                "clients": _clients(users),
                "decryption": "none",
            },
            "streamSettings": {
                "network": "tcp",
                "security": "reality",
                "realitySettings": {
                    "show": False,
                    "dest": f"{server_name}:443",
                    "xver": 0,
                    "serverNames": [server_name],
                    "privateKey": reality_private_key,
                    "shortIds": [reality["short_id"]],
                },
            },
        }
    ]
    if ws:
        inbounds.append(
            {
                "tag": "vless-ws-in",
                "listen": "0.0.0.0",
                "port": ws["port"],
                "protocol": "vless",
                "settings": {
                    "clients": _clients(users),
                    "decryption": "none",
                },
                "streamSettings": {
                    "network": "ws",
                    "security": "tls",
                    "tlsSettings": {
                        "serverName": ws["server_name"],
                        "alpn": ["http/1.1"],
                        "certificates": [
                            {
                                "certificateFile": ws["cert_file"],
                                "keyFile": ws["key_file"],
                            }
                        ],
                    },
                    "wsSettings": {
                        "path": ws["path"],
                        "headers": {"Host": ws["server_name"]},
                    },
                },
            }
        )
    return {
        "log": {"loglevel": "warning"},
        "inbounds": inbounds,
        "outbounds": [{"protocol": "freedom", "tag": "direct"}],
    }
