#!/usr/bin/env bash
# Deploys one RINF Atlas release on the server. The workflow .github/workflows/deploy.yml copies
# the tagged source (docker-compose.yml, config/, shapes/, site/, deploy/) to
# $ATLAS_HOME/releases/<version> and runs this script from there, as root:
#
#   bash $ATLAS_HOME/releases/2.1.0/deploy/server/deploy.sh 2.1.0 [--full-backup]
#
# Layout:  $ATLAS_HOME/.env                the settings, kept across releases (made on first run)
#          $ATLAS_HOME/releases/<version>   one folder per release, its .env a link to the above
#          $ATLAS_HOME/current              link to the release that runs
#          $ATLAS_HOME/local.yml            optional extra compose file of this server only
#          $BACKUPS                         backups made before each deploy
#
# Before it starts the new release it saves the `atlas` dataset (the app's own state: jobs,
# exports, settings, ERATV lookups) as N-Quads. When the TripleTrail image changes, or with
# --full-backup, it also stops TripleTrail and copies its whole volume: a newer TripleTrail
# upgrades the datasets in place and an older one cannot open them again (README.md,
# "Upgrading TripleTrail"). prod and uat need no backup beyond that: the worker reloads them
# from ERA. Nothing is rolled back automatically; deploy an older version to go back, and for a
# TripleTrail downgrade restore the volume copy first (deploy/server/README.md).
set -euo pipefail
VERSION="${1:?usage: deploy.sh <version> [--full-backup]}"
FULL_BACKUP=0; [ "${2:-}" = --full-backup ] && FULL_BACKUP=1
ATLAS_HOME="${ATLAS_HOME:-/opt/rinf-atlas}"
BACKUPS="${BACKUPS:-/var/backups/rinf-atlas}"
KEEP_STATE="${KEEP_STATE:-14}"      # atlas dataset dumps kept
KEEP_VOLUME="${KEEP_VOLUME:-2}"     # full volume copies kept
KEEP_RELEASES="${KEEP_RELEASES:-5}"
REL="$ATLAS_HOME/releases/$VERSION"
PROJECT=rinf-atlas-2
say() { echo "== $(date -u +%H:%M:%S) $*"; }

[ -f "$REL/docker-compose.yml" ] || { echo "no release at $REL" >&2; exit 1; }
install -d -m 700 "$BACKUPS"

# Settings: made once, then only edited by hand on the server.
if [ ! -f "$ATLAS_HOME/.env" ]; then
  say "first deploy: writing $ATLAS_HOME/.env from .env.example with a new token (edit it later as needed)"
  sed -e "s|^ATLAS_TRIPLETRAIL_TOKEN=.*|ATLAS_TRIPLETRAIL_TOKEN=$(openssl rand -hex 32)|" \
      -e "s|^ATLAS_HOST_IP=.*|ATLAS_HOST_IP=127.0.0.1|" \
      -e "s|^ATLAS_PUBLIC_URL=.*|ATLAS_PUBLIC_URL=${ATLAS_PUBLIC_URL:-}|" \
      "$REL/.env.example" > "$ATLAS_HOME/.env"
  chmod 600 "$ATLAS_HOME/.env"
fi
grep -q '^ATLAS_HOST_IP=127.0.0.1' "$ATLAS_HOME/.env" \
  || echo "warning: ATLAS_HOST_IP is not 127.0.0.1 in .env: the web port is open past the firewall" >&2
ln -sfn "$ATLAS_HOME/.env" "$REL/.env"

files="docker-compose.yml"
[ -f "$ATLAS_HOME/local.yml" ] && files="$files:$ATLAS_HOME/local.yml"
compose() { (cd "$REL" && COMPOSE_FILE="$files" ATLAS_VERSION="$VERSION" docker compose "$@"); }

# What runs now, and what the new release wants.
tt_running=$(docker ps --filter "label=com.docker.compose.project=$PROJECT" \
  --filter "label=com.docker.compose.service=tripletrail" --format '{{.Image}}' | head -1)
tt_new=$(compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["tripletrail"]["image"])')
say "deploying $VERSION; TripleTrail ${tt_running:-not running} -> $tt_new"

say "pulling images"
for attempt in 1 2 3; do
  compose pull --quiet && break
  [ "$attempt" = 3 ] && { echo "error: pull failed three times; nothing changed" >&2; exit 1; }
  sleep 20
done

stamp=$(date -u +%Y%m%dT%H%MZ)
if [ -n "$tt_running" ]; then
  say "saving the atlas dataset"
  token=$(grep '^ATLAS_TRIPLETRAIL_TOKEN=' "$ATLAS_HOME/.env" | cut -d= -f2-)
  f="$BACKUPS/atlas-$stamp.nq.gz"
  # Through the api container, which reaches TripleTrail on the compose network.
  if compose exec -T -e TOKEN="$token" api python -c '
import os, shutil, sys, urllib.request as u
r = u.urlopen(u.Request(os.environ["ATLAS_TRIPLETRAIL_URL"] + "/atlas/data",
    headers={"Accept": "application/n-quads", "Authorization": "Bearer " + os.environ["TOKEN"]}), timeout=600)
shutil.copyfileobj(r, sys.stdout.buffer)' | gzip > "$f.part" && [ -s "$f.part" ]; then
    mv "$f.part" "$f"; echo "   $f ($(du -h "$f" | cut -f1))"
  else
    rm -f "$f.part"; echo "error: could not save the atlas dataset; nothing deployed" >&2; exit 1
  fi
  ls -1t "$BACKUPS"/atlas-*.nq.gz | tail -n +"$((KEEP_STATE + 1))" | xargs -r rm -f
fi

if [ -n "$tt_running" ] && { [ "$tt_running" != "$tt_new" ] || [ "$FULL_BACKUP" = 1 ]; }; then
  vol="${PROJECT}_tripletrail"
  f="$BACKUPS/tripletrail-volume-$stamp.tar.gz"
  need=$(docker run --rm -v "$vol:/data:ro" alpine du -sk /data | cut -f1)
  free=$(df -Pk "$BACKUPS" | awk 'NR==2 {print $4}')
  [ "$free" -gt $((need + need / 4)) ] || { echo "error: $BACKUPS has ${free} KB free, the volume needs ${need} KB" >&2; exit 1; }
  say "stopping TripleTrail and copying its volume ($((need / 1024)) MB), as $tt_running wrote it"
  compose stop worker api web tripletrail
  docker run --rm -v "$vol:/data:ro" -v "$BACKUPS:/out" alpine \
    tar -czf "/out/$(basename "$f").part" -C /data .
  mv "$f.part" "$f"
  echo "$tt_running" > "${f%.tar.gz}.image"
  echo "   $f ($(du -h "$f" | cut -f1))"
  ls -1t "$BACKUPS"/tripletrail-volume-*.tar.gz | tail -n +"$((KEEP_VOLUME + 1))" \
    | while read -r old; do rm -f "$old" "${old%.tar.gz}.image"; done
fi

say "starting $VERSION"
compose up -d --remove-orphans
# Their bind mounts (shapes, config, site) point into the release folder, which a redeploy of
# the same version replaces: recreate them so they see the new one. TripleTrail mounts none.
compose up -d --no-deps --force-recreate worker api web
ln -sfn "$REL" "$ATLAS_HOME/current"

say "waiting for the api (TripleTrail opens its datasets first; an upgrade adds a little)"
port=$(grep '^ATLAS_PORT=' "$ATLAS_HOME/.env" | cut -d= -f2-); port="${port:-8080}"
for _ in $(seq 60); do
  if curl -fsS "http://127.0.0.1:$port/api/health" >/dev/null 2>&1; then
    say "up: http://127.0.0.1:$port answers"
    ls -1dt "$ATLAS_HOME"/releases/*/ | tail -n +"$((KEEP_RELEASES + 1))" \
      | while read -r old; do [ "$(readlink -f "$old")" = "$(readlink -f "$REL")" ] || rm -rf "$old"; done
    compose ps
    exit 0
  fi
  sleep 10
done
echo "error: /api/health did not answer within 10 minutes" >&2
compose ps
compose logs --tail 60 tripletrail api
exit 1
