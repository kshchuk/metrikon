#!/bin/sh
# Steps on the hub that need root: the systemd unit and (optionally) Caddy.
#
#   sh deploy/hub/install-root.sh
#
# Before running: edit deploy/hub/metrikon.service (User=, paths). For Caddy,
# copy Caddyfile.example to deploy/hub/Caddyfile and put in your domain(s).
# NOTE: the Caddy step REPLACES /etc/caddy/Caddyfile (the old one is kept as
# a timestamped .bak) -- merge your other sites into deploy/hub/Caddyfile first.
set -eu
D=$(cd "$(dirname "$0")" && pwd)
sudo install -m 644 "$D/metrikon.service" /etc/systemd/system/metrikon.service
sudo systemctl daemon-reload
sudo systemctl enable --now metrikon
if [ -f "$D/Caddyfile" ]; then
    sudo caddy validate --adapter caddyfile --config "$D/Caddyfile"
    if [ -f /etc/caddy/Caddyfile ]; then
        sudo cp /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.bak-$(date +%Y%m%d-%H%M%S)"
    fi
    sudo install -m 644 "$D/Caddyfile" /etc/caddy/Caddyfile
    sudo systemctl reload caddy
else
    echo "no $D/Caddyfile - Caddy left untouched"
fi
systemctl --no-pager status metrikon | head -5
