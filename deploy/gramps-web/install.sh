#!/bin/sh
# Gramps Web on the hub (Debian/Ubuntu/Raspberry Pi OS). Run once, as root:
#   sudo sh deploy/gramps-web/install.sh
# What it does: installs Docker (distribution packages), creates .env from
# .env.example if missing (then stops so you can edit it), starts the three
# containers from docker-compose.yml, and — if Caddy is installed and
# GRAMPSWEB_DOMAIN is set — appends a reverse-proxy block for that domain to
# /etc/caddy/Caddyfile (validating the result and keeping a backup first) and
# reloads Caddy. Finally adds the invoking user to the docker group so later
# updates (reimport.sh) need no sudo.
set -eu
D=$(cd "$(dirname "$0")" && pwd)
cd "$D"
if [ ! -f .env ]; then
    cp .env.example .env
    chmod 600 .env
    echo "Created $D/.env from .env.example — edit it (at least GRAMPSWEB_DOMAIN) and run again."
    exit 1
fi
DOMAIN=$(sed -n 's/^GRAMPSWEB_DOMAIN=//p' .env | tail -1)
PORT=$(sed -n 's/^GRAMPSWEB_PORT=//p' .env | tail -1)
PORT=${PORT:-5055}

apt-get update
apt-get install -y docker.io
apt-get install -y docker-compose-plugin 2>/dev/null || apt-get install -y docker-compose
systemctl enable --now docker
if docker compose version >/dev/null 2>&1; then DC="docker compose"; else DC="docker-compose"; fi
$DC pull
$DC up -d

if [ -n "$DOMAIN" ] && [ "$DOMAIN" != "tree.example.org" ] && command -v caddy >/dev/null 2>&1 \
        && [ -f /etc/caddy/Caddyfile ] && ! grep -q "^$DOMAIN " /etc/caddy/Caddyfile; then
    TMP=$(mktemp)
    cp /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.bak-before-gramps-web"
    { cat /etc/caddy/Caddyfile; echo;
      sed -e '/^#/d' -e "s/tree\.example\.org/$DOMAIN/" -e "s/127\.0\.0\.1:5055/127.0.0.1:$PORT/" \
          "$D/Caddyfile.example"; } > "$TMP"
    caddy validate --adapter caddyfile --config "$TMP"
    install -m 644 "$TMP" /etc/caddy/Caddyfile
    rm -f "$TMP"
    systemctl reload caddy
fi
if [ -n "${SUDO_USER:-}" ]; then
    usermod -aG docker "$SUDO_USER"
fi
echo
echo "Done. Open https://${DOMAIN:-<your domain>} — the first visit asks you to create the"
echo "owner (admin) account. Then import the tree: deploy/gramps-web/reimport.sh"
$DC ps
