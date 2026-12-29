#!/usr/bin/env bash
# Provision a bare Ubuntu 24.04 box into a J4M blank edge.
#
# This codifies, step for step, the setup that was done by hand for
# the production edges (Zurich, then Frankfurt): a hardened box whose
# only job is running edge/j4m_edge.py as a dumb relay in front of
# the core. It runs ON the new box, as root, once.
#
# Usage:
#   provision_edge.sh --name <edge-name> --target-host <core-address> \
#                     --token-file <file-with-the-fleet-edge-token> \
#                     [--edge-py <path-to-j4m_edge.py>]
#
# The fleet edge token is read from --token-file, written into the
# edge's env (mode 600), and the token file is shredded afterwards.
# The token itself is never printed.
#
# What it does:
#   - installs fail2ban, unattended-upgrades, ufw
#   - creates user "amir" (sudo, passwordless — the operator's
#     standing decision on his own boxes) and gives it root's
#     authorized keys (the keys the box was created with)
#   - disables root SSH login and all password authentication
#   - opens exactly the production edge's firewall: ssh, the relay
#     ports, and the three per-user door ranges
#   - installs the edge under /root/j4m-edge with its systemd unit
#     (plus the LimitNOFILE drop-in the door ranges need) and starts it
set -eu

NAME=""
TARGET_HOST=""
TOKEN_FILE=""
EDGE_PY="/root/j4m_edge.py"

while [ $# -gt 0 ]; do
    case "$1" in
        --name) NAME="$2"; shift 2 ;;
        --target-host) TARGET_HOST="$2"; shift 2 ;;
        --token-file) TOKEN_FILE="$2"; shift 2 ;;
        --edge-py) EDGE_PY="$2"; shift 2 ;;
        *) echo "provision_edge: unknown argument $1" >&2; exit 2 ;;
    esac
done

[ -n "$NAME" ] || { echo "provision_edge: --name is required" >&2; exit 2; }
[ -n "$TARGET_HOST" ] || { echo "provision_edge: --target-host is required" >&2; exit 2; }
[ -n "$TOKEN_FILE" ] && [ -s "$TOKEN_FILE" ] || { echo "provision_edge: --token-file must name a non-empty file" >&2; exit 2; }
[ -f "$EDGE_PY" ] || { echo "provision_edge: edge code not found at $EDGE_PY" >&2; exit 2; }
[ "$(id -u)" = "0" ] || { echo "provision_edge: must run as root" >&2; exit 2; }
[ -s /root/.ssh/authorized_keys ] || { echo "provision_edge: /root/.ssh/authorized_keys is empty; the box was created without keys" >&2; exit 2; }

step() { echo "provision_edge: $*"; }

step "packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq fail2ban unattended-upgrades ufw sudo python3 >/dev/null

step "user amir"
if ! id amir >/dev/null 2>&1; then
    useradd -m -s /bin/bash amir
fi
usermod -aG sudo amir
printf 'amir ALL=(ALL) NOPASSWD:ALL\n' > /etc/sudoers.d/amir-nopasswd
chmod 440 /etc/sudoers.d/amir-nopasswd
install -d -m 700 -o amir -g amir /home/amir/.ssh
install -m 600 -o amir -g amir /root/.ssh/authorized_keys /home/amir/.ssh/authorized_keys

step "sshd hardening"
cat > /etc/ssh/sshd_config.d/01-j4m-hardening.conf <<'EOF'
PermitRootLogin no
PasswordAuthentication no
ChallengeResponseAuthentication no
KbdInteractiveAuthentication no
EOF
sshd -t
systemctl restart ssh 2>/dev/null || systemctl restart sshd

step "firewall"
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw allow 22/tcp >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 443/tcp >/dev/null
ufw allow 443/udp >/dev/null
ufw allow 8443/udp >/dev/null
ufw allow 20000:20299/tcp >/dev/null
ufw allow 20300:20599/udp >/dev/null
ufw allow 20600:20899/udp >/dev/null
ufw --force enable >/dev/null

step "fail2ban and unattended upgrades"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
systemctl enable --now fail2ban >/dev/null 2>&1 || true

step "edge service"
install -d -m 750 /root/j4m-edge
install -m 644 "$EDGE_PY" /root/j4m-edge/j4m_edge.py
TOKEN="$(tr -d ' \t\r\n' < "$TOKEN_FILE")"
[ -n "$TOKEN" ] || { echo "provision_edge: token file held no token" >&2; exit 1; }
cat > /root/j4m-edge/edge.env <<EOF
J4M_EDGE_TARGET_HOST=$TARGET_HOST
J4M_EDGE_TCP_FORWARDS=443:443,80:8787,20000-20299:443
J4M_EDGE_UDP_FORWARDS=443:443,8443:8443,20300-20599:443,20600-20899:8443
J4M_EDGE_CORE_URL=http://$TARGET_HOST:8787
J4M_EDGE_NAME=$NAME
J4M_EDGE_TOKEN=$TOKEN
EOF
chmod 600 /root/j4m-edge/edge.env
unset TOKEN

cat > /etc/systemd/system/j4m-edge.service <<'EOF'
[Unit]
Description=J4M blank edge relay
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
WorkingDirectory=/root/j4m-edge
EnvironmentFile=/root/j4m-edge/edge.env
ExecStart=/usr/bin/python3 /root/j4m-edge/j4m_edge.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
install -d /etc/systemd/system/j4m-edge.service.d
cat > /etc/systemd/system/j4m-edge.service.d/limits.conf <<'EOF'
[Service]
LimitNOFILE=65535
EOF
systemctl daemon-reload
systemctl enable --now j4m-edge
sleep 2
systemctl is-active j4m-edge >/dev/null

step "shredding the token staging file"
shred -u "$TOKEN_FILE" 2>/dev/null || rm -f "$TOKEN_FILE"

step "done: edge $NAME is up"
