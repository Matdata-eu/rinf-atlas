#!/usr/bin/env bash
# Smoke test: load the bundled RINF sample into TripleTrail and query the stack.
#   docker compose up -d --build tripletrail api web
#   tests/smoke.sh             # BASE=http://localhost:8080 by default
# Then the browser tests: (cd web && npm run test:e2e)
set -euo pipefail
BASE="${BASE:-http://localhost:${ATLAS_PORT:-8080}}"
GRAPH="http://data.europa.eu/949/graph/0082"
here="$(cd "$(dirname "$0")" && pwd)"
compose=(docker compose -f "$here/../docker-compose.yml")

fail() { echo "FAIL: $*" >&2; exit 1; }
json() { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)"; }

echo "waiting for $BASE/api/health"
for _ in $(seq 1 60); do curl -fsS "$BASE/api/health" >/dev/null 2>&1 && break; sleep 2; done
curl -fsS "$BASE/api/health" >/dev/null || fail "API not healthy"

# ERA's SHACL shapes first (like a vocabulary graph), so loading the sample validates it.
gunzip -c "$here/fixtures/era-shacl.nt.gz" > "$here/fixtures/era-shacl.nt"
gunzip -c "$here/fixtures/lu-sample.nt.gz" | cat - "$here/fixtures/gc-op.nt" "$here/fixtures/kp-nogeom.nt" "$here/fixtures/kp-positions.nt" "$here/fixtures/op-future.nt" "$here/fixtures/radius-zero.nt" > "$here/fixtures/lu-sample.nt"
trap 'rm -f "$here/fixtures/era-shacl.nt" "$here/fixtures/lu-sample.nt"' EXIT
load() { "${compose[@]}" run --rm --no-deps -T -v "$here/fixtures:/fixtures:ro" worker atlas load-file --env prod "$@"; }
echo "loading ERA SHACL shapes"
load --vocab --no-validate --graph http://data.europa.eu/949/graph/rinf/shacl /fixtures/era-shacl.nt
echo "loading the sample (validates it)"
load --graph "$GRAPH" /fixtures/lu-sample.nt

echo "checking the api"
meta=$(curl -fsS "$BASE/api/meta?env=prod")
[ "$(echo "$meta" | json "d['datasets']['loaded']")" -ge 1 ] || fail "no dataset loaded"
ops=$(echo "$meta" | json "next(c['count'] for c in d['classes'] if c['class']=='operational-point')")
[ "$ops" -gt 0 ] || fail "no operational points counted"
[ "$(echo "$meta" | json "d['quality']['validated']")" -ge 1 ] || fail "the sample was not validated"
html=$(curl -fsS "$BASE/api/datasets?env=prod" | json "next(x['quality']['html'] for x in d if x['graph_iri']=='$GRAPH')")
[ "$html" = True ] || fail "no shacl-report HTML viewer of the sample's report"
# the page is large: grep reads all of it (grep -q would close the pipe and fail curl under pipefail)
curl -fsS "$BASE/api/quality/report?env=prod&graph=$GRAPH&format=html" | grep -c "shacl-report" >/dev/null || fail "the HTML report"

echo "checking TripleTrail behind /tt/"
tt=$(curl -fsS "$BASE/tt/prod/tiles/features?collection=operational-point&limit=1" | json "d['total']")
[ "$tt" = "$ops" ] || fail "TripleTrail lists $tt operational points, the api counts $ops"
iri=$(curl -fsS "$BASE/tt/prod/tiles/features?collection=operational-point&limit=1" | json "d['features'][0]['iri']")
curl -fsS "$BASE/api/feature?env=prod&iri=$(python3 -c "import urllib.parse,sys; print(urllib.parse.quote(sys.argv[1], safe=''))" "$iri")" \
  | json "d['classes']" | grep -q operational-point || fail "feature detail of $iri"
code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/tt/atlas/tiles/facets")
[ "$code" = 404 ] || fail "the atlas dataset is reachable through /tt/ ($code)"
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/tt/prod/tiles/features")
[ "$code" = 403 ] || fail "POST through /tt/ answered $code"
# Web maps on other sites may read the tiles and the OGC API, and nothing else.
cors() { curl -s -o /dev/null -D - -H 'Origin: https://map.example' "$BASE$1" | tr -d '\r' | grep -i '^access-control-' || true; }
for path in tiles/style.json "tiles/features?collection=operational-point&limit=1" "tiles/features?collection=nope" ogc ogc/collections/nope; do
  [ "$(cors "/tt/prod/$path" | tr '[:upper:]' '[:lower:]')" = "access-control-allow-origin: *" ] || fail "no single Access-Control-Allow-Origin on $path"
done
for path in "/api/meta?env=prod" /tt/atlas/tiles/style.json /tt/prod/describe /tt/prod/query /; do
  [ -z "$(cors "$path")" ] || fail "$path answers other sites"
done
# The describe page's own files load, and nothing else of TripleTrail's tools app is reachable.
page=$(curl -fsS -G -H 'Accept: text/html' "$BASE/tt/prod/describe" --data-urlencode "iri=$iri")
assets=$(grep -oE '(src|href)="/tt/(~/assets|\$/ui)/[^"]+"' <<<"$page" | cut -d'"' -f2 | sort -u)
grep -q '/describe.js$' <<<"$assets" || fail "the describe page names no describe.js"
for a in $assets; do curl -fsS -o /dev/null "$BASE$a" || fail "the describe page's $a does not load"; done
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE$(grep '/describe.js$' <<<"$assets")")
[ "$code" = 403 ] || fail "POST to a describe page's script answered $code"
for path in '~/prod/explore' '~/prod/map' '~/config.json' '~/assets/%2e%2e/prod/explore' '$/datasets'; do
  code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/tt/$path")
  [ "$code" = 404 ] || fail "/tt/$path is reachable ($code)"
done
echo "checking exports"
state=$(python3 -c "import base64,json; print(base64.urlsafe_b64encode(json.dumps({'env':'prod','classes':['operational-point']}).encode()).decode().rstrip('='))")
rows=$(curl -fsS "$BASE/api/export?state=$state&format=csv" | tail -n +2 | wc -l)
later=$(curl -fsS -G "$BASE/tt/prod/tiles/features" -d collection=operational-point -d limit=1 \
  --data-urlencode "validity=https://rinf-atlas.matdata.eu/ns#NotValidYet" | json "d['total']")
[ "$later" = 1 ] || fail "$later operational points are not valid yet, the sample has 1"
valid=$(curl -fsS "$BASE/tt/prod/tiles/features?collection=operational-point&validity.missing=true&limit=1" | json "d['total']")
[ "$rows" = "$valid" ] && [ "$rows" -lt "$ops" ] || fail "the quick export has $rows rows for $valid operational points valid today"
eid=$(curl -fsS -X POST "$BASE/api/exports" -H 'Content-Type: application/json' \
  -d '{"state":{"env":"prod","classes":["operational-point"]},"format":"geojson"}' | json "d['id']")
"${compose[@]}" run --rm --no-deps -T worker atlas exports
[ "$(curl -fsS "$BASE/api/exports/$eid" | json "d['status']")" = done ] || fail "export $eid did not finish"
n=$(curl -fsS "$BASE/api/exports/$eid/download" | json "sum(1 for f in d['features'] if f['geometry'])")
[ "$n" -gt 0 ] && [ "$n" -le "$ops" ] || fail "the GeoJSON export has $n located operational points"
curl -fsS "$BASE/api/exports/$eid/recipe" | grep -q "tiles/features" || fail "export recipe"
echo "OK: $ops operational points"
