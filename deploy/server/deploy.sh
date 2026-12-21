#!/usr/bin/env bash
# Deploys one RINF Atlas release on the server. The workflow .github/workflows/deploy.yml copies
# the tagged source (docker-compose.yml, config/, shapes/, describe-shapes/, site/, deploy/) to
# $ATLAS_HOME/releases/<version> and runs this script from there, as root:
#
#   bash $ATLAS_HOME/releases/2.1.0/deploy/server/deploy.sh 2.1.0 [--full-backup] [--no-state-backup]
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
VERSION="${1:?usage: deploy.sh <version> [--full-backup] [--no-state-backup]}"; shift
FULL_BACKUP=0; STATE_BACKUP=1
for arg in "$@"; do
  case "$arg" in
    --full-backup) FULL_BACKUP=1 ;;
    --no-state-backup) STATE_BACKUP=0 ;;   # only when the dump itself cannot work; see README
    *) echo "unknown option $arg" >&2; exit 1 ;;
  esac
done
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

# Settings: made once, then only edited by hand on the server. When the TripleTrail demo's
# shared TripleTrail runs on this host (its network exists and its .env has the admin token),
# the first deploy uses it instead of a TripleTrail of Atlas's own.
DEMO_ENV="${DEMO_ENV:-/opt/tripletrail-demo/.env}"
if [ ! -f "$ATLAS_HOME/.env" ]; then
  token=$(openssl rand -hex 32); network=""
  if docker network inspect tripletrail-shared >/dev/null 2>&1 && grep -q '^ADMIN_TOKEN=.' "$DEMO_ENV" 2>/dev/null; then
    token=$(grep '^ADMIN_TOKEN=' "$DEMO_ENV" | cut -d= -f2-); network=tripletrail-shared
    say "first deploy: using the TripleTrail demo's shared TripleTrail (network $network)"
  fi
  say "first deploy: writing $ATLAS_HOME/.env from .env.example (edit it later as needed)"
  sed -e "s|^ATLAS_TRIPLETRAIL_TOKEN=.*|ATLAS_TRIPLETRAIL_TOKEN=$token|" \
      -e "s|^ATLAS_HOST_IP=.*|ATLAS_HOST_IP=127.0.0.1|" \
      -e "s|^ATLAS_PUBLIC_URL=.*|ATLAS_PUBLIC_URL=${ATLAS_PUBLIC_URL:-}|" \
      "$REL/.env.example" > "$ATLAS_HOME/.env"
  [ -z "$network" ] || printf 'ATLAS_TRIPLETRAIL_NETWORK=%s\nATLAS_TRIPLETRAIL_DATASETS=prod=rinf-prod,uat=rinf-uat\n' \
    "$network" >> "$ATLAS_HOME/.env"
  chmod 600 "$ATLAS_HOME/.env"
fi
# A TripleTrail of another compose project (deploy/server/shared-tripletrail.yml): its deploy
# owns the TripleTrail version and its backups; this script still saves the atlas dataset.
shared=$(grep '^ATLAS_TRIPLETRAIL_NETWORK=' "$ATLAS_HOME/.env" | cut -d= -f2- || true)
# deploy/server/server.yml keeps the web port on 127.0.0.1 whatever .env says.
ln -sfn "$ATLAS_HOME/.env" "$REL/.env"
# The instance's own privacy page (git-ignored, so not in the tagged site/): kept beside .env.
# The first deploy seeds it from matdata.eu's statement; later deploys keep edits made on the server.
if [ ! -f "$ATLAS_HOME/site/privacy.html" ] && [ -f "$REL/deploy/server/privacy.matdata.html" ]; then
  install -D -m 644 "$REL/deploy/server/privacy.matdata.html" "$ATLAS_HOME/site/privacy.html"
  echo "privacy page: seeded $ATLAS_HOME/site/privacy.html from deploy/server/privacy.matdata.html"
fi
[ -f "$ATLAS_HOME/site/privacy.html" ] && install -D -m 644 "$ATLAS_HOME/site/privacy.html" "$REL/site/privacy.html"

files="docker-compose.yml:deploy/server/server.yml"
[ -n "$shared" ] && files="$files:deploy/server/shared-tripletrail.yml"
[ -f "$ATLAS_HOME/local.yml" ] && files="$files:$ATLAS_HOME/local.yml"
compose() { (cd "$REL" && COMPOSE_FILE="$files" ATLAS_VERSION="$VERSION" docker compose "$@"); }

# What ran last, and what the new release wants. Stopped containers count too: a deploy that
# stopped the stack and then failed must not let the next one skip the backups.
tt_id=$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT" \
  --filter "label=com.docker.compose.service=tripletrail" | head -1)
tt_running=""; [ -n "$tt_id" ] && tt_running=$(docker inspect -f '{{.Config.Image}}' "$tt_id")
if [ -n "$shared" ]; then
  docker network inspect "$shared" >/dev/null 2>&1 \
    || { echo "error: network $shared does not exist: deploy the TripleTrail demo first" >&2; exit 1; }
  tt_id=""; tt_running=""; tt_new="the shared one on $shared"
  [ "$FULL_BACKUP" = 0 ] || echo "warning: --full-backup does nothing on a shared TripleTrail: its volume is the TripleTrail demo's to back up" >&2
else
  tt_new=$(compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["tripletrail"]["image"])')
fi
say "deploying $VERSION; TripleTrail ${tt_running:-none of its own} -> $tt_new"

say "pulling images"
for attempt in 1 2 3; do
  compose pull --quiet && break
  [ "$attempt" = 3 ] && { echo "error: pull failed three times; nothing changed" >&2; exit 1; }
  sleep 20
done

# Puts the old stack back (its own containers, old images) if a step below fails before the new
# release starts, so a failed deploy leaves the site as it was.
stopped=0
restore() {
  rm -f "$BACKUPS"/*.part
  if [ "$stopped" = 1 ]; then
    echo "error: deploy failed; starting the previous containers again" >&2
    docker ps -aq --filter "label=com.docker.compose.project=$PROJECT" | xargs -r docker start >/dev/null || true
  fi
}
trap restore ERR

stamp=$(date -u +%Y%m%dT%H%MZ)
# Something to save: Atlas's own TripleTrail exists, or a release ran before on the shared one.
if { [ -n "$tt_running" ] || { [ -n "$shared" ] && [ -e "$ATLAS_HOME/current" ]; }; } && [ "$STATE_BACKUP" = 1 ]; then
  say "saving the atlas dataset"
  if [ -n "$tt_id" ] && [ "$(docker inspect -f '{{.State.Running}}' "$tt_id")" != true ]; then
    docker start "$tt_id" >/dev/null; sleep 20
  fi
  token=$(grep '^ATLAS_TRIPLETRAIL_TOKEN=' "$ATLAS_HOME/.env" | cut -d= -f2-)
  f="$BACKUPS/atlas-$stamp.nq.gz"
  # A one-off container of the new api image on the compose network: works whether or not the
  # api runs (a fix release may be for a broken api).
  compose run --rm --no-deps -T -e TOKEN="$token" api python -c '
import os, shutil, sys, urllib.request as u
r = u.urlopen(u.Request(os.environ["ATLAS_TRIPLETRAIL_URL"] + "/atlas/data",
    headers={"Accept": "application/n-quads", "Authorization": "Bearer " + os.environ["TOKEN"]}), timeout=600)
shutil.copyfileobj(r, sys.stdout.buffer)' | gzip > "$f.part"
  [ -n "$(gzip -dc "$f.part" | head -c 1)" ] || { echo "error: the atlas dataset came back empty; nothing deployed" >&2; false; }
  mv "$f.part" "$f"; echo "   $f ($(du -h "$f" | cut -f1))"
  ls -1t "$BACKUPS"/atlas-*.nq.gz | tail -n +"$((KEEP_STATE + 1))" | xargs -r rm -f
fi

if [ -n "$tt_running" ] && { [ "$tt_running" != "$tt_new" ] || [ "$FULL_BACKUP" = 1 ]; }; then
  vol="${PROJECT}_tripletrail"
  f="$BACKUPS/tripletrail-volume-$stamp.tar.gz"
  need=$(docker run --rm -v "$vol:/data:ro" alpine du -sk /data | cut -f1)
  free=$(df -Pk "$BACKUPS" | awk 'NR==2 {print $4}')
  [ "$free" -gt $((need + need / 4)) ] || { echo "error: $BACKUPS has ${free} KB free, the volume needs ${need} KB" >&2; false; }
  say "stopping the stack and copying TripleTrail's volume ($((need / 1024)) MB), as $tt_running wrote it"
  stopped=1
  docker ps -q --filter "label=com.docker.compose.project=$PROJECT" | xargs -r docker stop >/dev/null
  docker run --rm -v "$vol:/data:ro" -v "$BACKUPS:/out" alpine \
    tar -czf "/out/$(basename "$f").part" -C /data .
  mv "$f.part" "$f"
  echo "$tt_running" > "${f%.tar.gz}.image"
  echo "   $f ($(du -h "$f" | cut -f1))"
  ls -1t "$BACKUPS"/tripletrail-volume-*.tar.gz | tail -n +"$((KEEP_VOLUME + 1))" \
    | while read -r old; do rm -f "$old" "${old%.tar.gz}.image"; done
fi
trap - ERR

say "starting $VERSION"
compose up -d --remove-orphans
# Their bind mounts (shapes, describe-shapes, config, site) point into the release folder, which a redeploy of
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
