#!/usr/bin/env bash
# Vendor RINF Routing's rule file, pinned (rinf-atlas#176): RINF Atlas and RINF Routing check
# vehicle compatibility with the same rules. Usage: scripts/sync-rules.sh <tag or commit>
# Writes third_party/rinf-routing/rules.ttl, its LICENSE and VERSION; review the diff and run
# `pytest worker/tests/test_shared_rules.py` (the parity test) before committing.
set -euo pipefail
ref="${1:?usage: scripts/sync-rules.sh <rinf-routing tag or commit>}"
dir="$(cd "$(dirname "$0")/.." && pwd)/third_party/rinf-routing"
url="https://raw.githubusercontent.com/Matdata-eu/rinf-routing/${ref}/rules/rules.ttl"
tmp="$(mktemp)"
curl -fsSL "$url" -o "$tmp"
mv "$tmp" "$dir/rules.ttl"
curl -fsSL "https://raw.githubusercontent.com/Matdata-eu/rinf-routing/${ref}/LICENSE" -o "$dir/LICENSE"
printf 'Matdata-eu/rinf-routing %s rules/rules.ttl\n' "$ref" > "$dir/VERSION"
echo "rules.ttl from rinf-routing ${ref}"
