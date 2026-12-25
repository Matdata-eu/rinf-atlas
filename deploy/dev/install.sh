#!/bin/bash
# Sets up rinf-atlas-dev.matdata.eu on the production server (deploy/dev/README.md): a second
# RINF Atlas that follows main, with its own TripleTrail (main's image), loading UAT only.
# Run as root from a copy of this repository at main, once; again to change a setting it owns
# (the ports) or to install a changed update.sh or timer right away:
#
#   sudo bash deploy/dev/install.sh
#
# Asks for the Cloudflare Tunnel's token the first time (or takes ATLAS_DEV_TUNNEL_TOKEN).
# It touches only /opt/rinf-atlas-dev, the compose project rinf-atlas-dev and the systemd units
# rinf-atlas-dev-update.{service,timer}. Production (/opt/rinf-atlas, the shared TripleTrail),
# the TripleTrail demo and dev, ViaFerra and the host's Caddy are left as they are.
set -euo pipefail
DEV="${ATLAS_DEV_HOME:-/opt/rinf-atlas-dev}"
REPO=$(cd "$(dirname "$0")/../.." && pwd)
PROJECT=rinf-atlas-dev
: "${ATLAS_DEV_PORT:=8095}" "${ATLAS_DEV_API_PORT:=8096}" "${ATLAS_DEV_TT_PORT:=8097}"
: "${ATLAS_DEV_PUBLIC_URL:=https://rinf-atlas-dev.matdata.eu}"
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)" >&2; exit 1; }
for cmd in docker curl flock openssl; do
  command -v "$cmd" >/dev/null || { echo "$cmd is missing" >&2; exit 1; }
done
install -d -m 755 "$DEV" "$DEV/releases"
say() { echo "$(date -u +%FT%TZ) $*" | tee -a "$DEV/status.log"; }

# Ports: free, or already ours.
ours=$(docker ps -q --filter "label=com.docker.compose.project=$PROJECT" | head -1)
for p in "$ATLAS_DEV_PORT" "$ATLAS_DEV_API_PORT" "$ATLAS_DEV_TT_PORT"; do
  if [ -z "$ours" ] && ss -tlnH "sport = :$p" | grep -q .; then
    echo "port $p is taken; choose others with ATLAS_DEV_PORT, ATLAS_DEV_API_PORT, ATLAS_DEV_TT_PORT" >&2; exit 1
  fi
done

if [ ! -f "$DEV/.env" ]; then
  token="${ATLAS_DEV_TUNNEL_TOKEN:-}"
  if [ -z "$token" ] && [ -t 0 ]; then
    read -rsp "Cloudflare Tunnel token for dev (Zero Trust, Networks, Tunnels): " token; echo
  fi
  [ -n "$token" ] || { echo "no tunnel token: set ATLAS_DEV_TUNNEL_TOKEN or run this in a terminal" >&2; exit 1; }
  umask 077
  # Production's .env.example with dev's values; dev's own token, never production's.
  sed -e "s|^ATLAS_TRIPLETRAIL_TOKEN=.*|ATLAS_TRIPLETRAIL_TOKEN=$(openssl rand -hex 32)|" \
      -e "s|^ATLAS_HOST_IP=.*|ATLAS_HOST_IP=127.0.0.1|" \
      -e "s|^ATLAS_ENVS=.*|ATLAS_ENVS=uat|" \
      -e "s|^ATLAS_PUBLIC_URL=.*|ATLAS_PUBLIC_URL=$ATLAS_DEV_PUBLIC_URL|" \
      -e "s|^ATLAS_INDEXING=.*|ATLAS_INDEXING=off|" \
      -e "s|^ATLAS_VERSION=.*|ATLAS_VERSION=edge|" \
      "$REPO/.env.example" > "$DEV/.env"
  cat >> "$DEV/.env" <<ENV

# --- dev only (deploy/dev/README.md)
# Cloudflare Tunnel of rinf-atlas-dev.matdata.eu (cloudflared in deploy/dev/dev.yml).
ATLAS_DEV_TUNNEL_TOKEN=$token
# TripleTrail image to follow; update.sh pulls it every 5 minutes. A release such as
# ghcr.io/matdata-eu/tripletrail:0.7.1 keeps dev on that one.
ATLAS_DEV_TRIPLETRAIL_SOURCE=ghcr.io/matdata-eu/tripletrail:main
# When a new TripleTrail is taken (it rebuilds dev's indexes, leaving the map empty for minutes):
# HH:MM-HH:MM in ATLAS_DEV_TRIPLETRAIL_TZ, or always. Atlas builds arrive at any time.
ATLAS_DEV_TRIPLETRAIL_WINDOW=01:00-05:00
ATLAS_DEV_TRIPLETRAIL_TZ=Europe/Brussels
# Caps (deploy/dev/dev.yml). With PROD loaded too (ATLAS_ENVS=), give TripleTrail 24g or more.
ATLAS_DEV_TT_MEM=10g
ATLAS_DEV_TT_CPUS=2
ATLAS_DEV_WORKER_MEM=3g
ENV
  umask 022
  say "wrote $DEV/.env (UAT only; ATLAS_ENVS= loads PROD too)"
fi
# The ports are install.sh's to set (update.sh reads ATLAS_PORT for its health check).
sed -i -e "s|^ATLAS_PORT=.*|ATLAS_PORT=$ATLAS_DEV_PORT|" \
       -e "s|^ATLAS_API_PORT=.*|ATLAS_API_PORT=$ATLAS_DEV_API_PORT|" \
       -e "s|^ATLAS_TRIPLETRAIL_PORT=.*|ATLAS_TRIPLETRAIL_PORT=$ATLAS_DEV_TT_PORT|" "$DEV/.env"
chmod 600 "$DEV/.env"

install -m 755 "$REPO/deploy/dev/update.sh" "$DEV/update.sh"
cat > /etc/systemd/system/rinf-atlas-dev-update.service <<UNIT
[Unit]
Description=Update rinf-atlas-dev.matdata.eu to main's latest build
After=docker.service network-online.target
Requires=docker.service

[Service]
Type=oneshot
ExecStart=$DEV/update.sh
TimeoutStartSec=45min
UNIT
cat > /etc/systemd/system/rinf-atlas-dev-update.timer <<UNIT
[Unit]
Description=Check for a new RINF Atlas main build every 5 minutes

[Timer]
OnBootSec=5min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable rinf-atlas-dev-update.timer >/dev/null

say "first update (pulls main's images, starts dev, waits for it to answer)"
if "$DEV/update.sh" && [ -L "$DEV/current" ]; then
  systemctl start rinf-atlas-dev-update.timer
  say "installed: dev answers on 127.0.0.1:$ATLAS_DEV_PORT and through the tunnel; the worker now loads UAT (status: $ATLAS_DEV_PUBLIC_URL, Datasets)"
else
  systemctl start rinf-atlas-dev-update.timer
  say "the first update did not finish; see $DEV/status.log. The timer tries again every 5 minutes."
  exit 1
fi
