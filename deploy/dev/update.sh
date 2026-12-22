#!/bin/bash
# Follows main on rinf-atlas-dev.matdata.eu (deploy/dev/README.md). Run as root by the systemd
# timer rinf-atlas-dev-update.timer every 5 minutes, or by hand to update now:
#
#   sudo /opt/rinf-atlas-dev/update.sh
#
# 1. Pulls the api's `edge` image (main's newest build) and reads the commit it was built from.
# 2. Waits until the worker, api and web images of that commit (sha-<commit>) are all published.
# 3. Takes that commit's compose file, config, shapes, describe-shapes and site from GitHub into
#    releases/<commit>, so the images and the files they mount always match.
# 4. Pulls TripleTrail's main image (ATLAS_DEV_TRIPLETRAIL_SOURCE), but only in the night window
#    ATLAS_DEV_TRIPLETRAIL_WINDOW (default 01:00-05:00 Europe/Brussels): a new TripleTrail rebuilds
#    dev's map and facet indexes, which leaves the map empty for 5 to 15 minutes.
# 5. When either changed, starts the new build and waits for /api/health. When it is not healthy
#    within 10 minutes it goes back to the build before and skips this one until main moves on.
#
# Pulls only: no deploy key, token or secret in any repository or workflow.
# Log: /opt/rinf-atlas-dev/status.log and journalctl -u rinf-atlas-dev-update.
set -euo pipefail
DEV="${ATLAS_DEV_HOME:-/opt/rinf-atlas-dev}"
PROJECT=rinf-atlas-dev
LOG="$DEV/status.log"
KEEP_RELEASES=3
exec 9>"$DEV/update.lock"
flock -n 9 || exit 0
say() { echo "$(date -u +%FT%TZ) $*" | tee -a "$LOG"; }
setting() { { grep "^$1=" "$DEV/.env" || true; } | tail -1 | cut -d= -f2-; }

IMAGE=$(setting ATLAS_IMAGE); IMAGE="${IMAGE:-ghcr.io/matdata-eu/rinf-atlas}"
TT_SOURCE=$(setting ATLAS_DEV_TRIPLETRAIL_SOURCE); TT_SOURCE="${TT_SOURCE:-ghcr.io/matdata-eu/tripletrail:main}"
TT_WINDOW=$(setting ATLAS_DEV_TRIPLETRAIL_WINDOW); TT_WINDOW="${TT_WINDOW:-01:00-05:00}"
TT_TZ=$(setting ATLAS_DEV_TRIPLETRAIL_TZ); TT_TZ="${TT_TZ:-Europe/Brussels}"
PORT=$(setting ATLAS_PORT); PORT="${PORT:-8095}"
SOURCE_URL="${ATLAS_DEV_SOURCE_URL:-https://codeload.github.com/Matdata-eu/rinf-atlas/tar.gz}"

compose() {   # compose <release folder> <image tag> <args...>
  local rel=$1 tag=$2; shift 2
  (cd "$rel" && ATLAS_VERSION="$tag" docker compose -p "$PROJECT" --env-file "$DEV/.env" \
    -f docker-compose.yml -f deploy/server/server.yml -f deploy/dev/dev.yml "$@")
}
healthy() { curl -fsS -m 10 "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; }
wait_healthy() { for _ in $(seq 60); do healthy && return 0; sleep 10; done; return 1; }
image_id() { docker image inspect -f '{{.Id}}' "$1" 2>/dev/null || true; }

# --- 1, 2: main's newest complete build
docker pull -q "$IMAGE-api:edge" >/dev/null || { say "pull of $IMAGE-api:edge failed; trying again later"; exit 0; }
rev=$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$IMAGE-api:edge")
[[ "$rev" =~ ^[0-9a-f]{40}$ ]] || { say "edge image has no commit label ($rev)"; exit 1; }
short=${rev:0:7}; tag="sha-$short"
for svc in worker api web; do
  # Still building (each image is its own job in "Publish images"): try again on the next tick.
  docker pull -q "$IMAGE-$svc:$tag" >/dev/null 2>&1 || exit 0
done

# --- 4: TripleTrail's main
# In the window (HH:MM-HH:MM, may wrap past midnight; "always" = any time), or when dev has none yet.
in_window() {
  [ "$TT_WINDOW" = always ] && return 0
  local now from to; now=$(TZ="$TT_TZ" date +%H%M); from=${TT_WINDOW%-*}; to=${TT_WINDOW#*-}
  from=${from/:/}; to=${to/:/}
  if [ "$from" -le "$to" ]; then [ "$now" -ge "$from" ] && [ "$now" -lt "$to" ]
  else [ "$now" -ge "$from" ] || [ "$now" -lt "$to" ]; fi
}
tt_cur=$(image_id rinf-atlas-dev-tripletrail:current)
if [ -z "$tt_cur" ] || in_window; then
  docker pull -q "$TT_SOURCE" >/dev/null || say "pull of $TT_SOURCE failed; keeping the TripleTrail we have"
  tt_new=$(image_id "$TT_SOURCE")
else
  tt_new="$tt_cur"   # a newer TripleTrail waits for the night window
fi
[ -n "$tt_new" ] || tt_new="$tt_cur"
[ -n "$tt_new" ] || { say "no TripleTrail image ($TT_SOURCE)"; exit 1; }

cur_rel=""; [ -L "$DEV/current" ] && cur_rel=$(readlink -f "$DEV/current")
cur_short=$(basename "${cur_rel:-none}")
tt_running=$(docker ps -q --filter "label=com.docker.compose.project=$PROJECT" \
  --filter "label=com.docker.compose.service=tripletrail" | head -1 | xargs -r docker inspect -f '{{.Image}}')
if [ "$short" = "$cur_short" ] && [ "$tt_new" = "$tt_running" ]; then exit 0; fi
if [ "$short ${tt_new:7:12}" = "$(cat "$DEV/skip" 2>/dev/null)" ]; then exit 0; fi

# --- 3: the commit's files
REL="$DEV/releases/$short"
if [ ! -f "$REL/deploy/dev/dev.yml" ]; then
  rm -rf "$REL.new" && mkdir -p "$REL.new"
  if ! curl -fsSL -m 300 "$SOURCE_URL/$rev" | tar -xz --strip-components=1 -C "$REL.new" \
      --wildcards --no-wildcards-match-slash '*/docker-compose.yml' '*/.env.example' '*/config' '*/shapes' '*/describe-shapes' \
      '*/site' '*/deploy'; then
    rm -rf "$REL.new"; say "could not fetch the source of $short; trying again later"; exit 0
  fi
  rm -rf "$REL" && mv "$REL.new" "$REL"
fi
ln -sfn "$DEV/.env" "$REL/.env"

# --- 5: start it
say "updating to main $short (TripleTrail ${tt_new:7:12}; was ${cur_short}, TripleTrail ${tt_running:7:12})"
tt_prev_old=$(image_id rinf-atlas-dev-tripletrail:previous)
if [ "$tt_new" != "$tt_cur" ]; then
  [ -n "$tt_cur" ] && docker tag "$tt_cur" rinf-atlas-dev-tripletrail:previous
  docker tag "$tt_new" rinf-atlas-dev-tripletrail:current
fi
# A failed start is handled like an unhealthy one: back to the build before.
start() {   # start <release folder> <image tag> <recreate 0|1>
  compose "$1" "$2" up -d --quiet-pull --remove-orphans || return 1
  # Their bind mounts (shapes, config, site, ...) point into the release folder.
  [ "$3" = 0 ] || compose "$1" "$2" up -d --no-deps --force-recreate worker api web
}
recreate=1; [ "$short" = "$cur_short" ] && recreate=0

if start "$REL" "$tag" "$recreate" && wait_healthy; then
  ln -sfn "$REL" "$DEV/current"
  rm -f "$DEV/skip"
  say "ready: main $short, TripleTrail $(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.version"}}' "$tt_new" 2>/dev/null) ${tt_new:7:12}"
  # This script follows main too (the running copy keeps its own open file).
  install -m 755 "$REL/deploy/dev/update.sh" "$DEV/update.sh"
  # Old release folders and their images; the build before stays, to go back to.
  ls -1dt "$DEV"/releases/*/ | tail -n +"$((KEEP_RELEASES + 1))" | while read -r old; do
    old=$(basename "$old")
    for svc in worker api web; do docker image rm "$IMAGE-$svc:sha-$old" >/dev/null 2>&1 || true; done
    rm -rf "${DEV:?}/releases/$old"
  done
  if [ -n "$tt_prev_old" ] && [ "$tt_prev_old" != "$tt_cur" ] && [ "$tt_prev_old" != "$tt_new" ]; then
    docker image rm "$tt_prev_old" >/dev/null 2>&1 || true
  fi
  exit 0
fi

compose "$REL" "$tag" logs --tail 40 tripletrail worker api >>"$LOG" 2>&1 || true
echo "$short ${tt_new:7:12}" > "$DEV/skip"
if [ -z "$cur_rel" ] || [ ! -d "$cur_rel" ]; then
  say "FAILED: main $short did not start or is not healthy after 10 minutes (no earlier build to go back to)"; exit 1
fi
say "FAILED: main $short did not start or is not healthy after 10 minutes; going back to $cur_short"
# TripleTrail: the one that ran before (also when it is the new one: then only Atlas changed,
# and an older TripleTrail may not open the store), else the one tagged previous.
tt_back="$tt_running"
[ -n "$tt_back" ] || tt_back=$(image_id rinf-atlas-dev-tripletrail:previous)
if [ -n "$tt_back" ] && [ "$tt_back" != "$tt_new" ]; then docker tag "$tt_back" rinf-atlas-dev-tripletrail:current; fi
if start "$cur_rel" "sha-$cur_short" 1 && wait_healthy; then say "back on $cur_short; main $short is skipped until main or TripleTrail moves on"
else say "FAILED: the build before does not start either (a newer TripleTrail store format?); see deploy/dev/README.md"; fi
exit 1
