#!/usr/bin/env bash
# Vendor RINF Routing's rule file, pinned (rinf-atlas#176), from the public rules repository
# Matdata-eu/rinf-routing-rules (CC BY 4.0, rinf-routing#440): RINF Atlas and RINF Routing
# check vehicle compatibility with the same rules. Usage: scripts/sync-rules.sh <tag or commit>
# Writes third_party/rinf-routing/rules.ttl, its LICENSE and VERSION, and regenerates
# shapes/compatibility.ttl from it (python -m atlas.shared_rules; needs ./worker installed).
# Review the diff and run the tests before committing.
set -euo pipefail
ref="${1:?usage: scripts/sync-rules.sh <rinf-routing-rules tag or commit>}"
dir="$(cd "$(dirname "$0")/.." && pwd)/third_party/rinf-routing"
url="https://raw.githubusercontent.com/Matdata-eu/rinf-routing-rules/${ref}/rules/rules.ttl"
tmp="$(mktemp)"
curl -fsSL "$url" -o "$tmp"
mv "$tmp" "$dir/rules.ttl"
curl -fsSL "https://raw.githubusercontent.com/Matdata-eu/rinf-routing-rules/${ref}/LICENSE" -o "$dir/LICENSE"
printf 'Matdata-eu/rinf-routing-rules %s rules/rules.ttl\n' "$ref" > "$dir/VERSION"
echo "rules.ttl from rinf-routing-rules ${ref}"
cd "$dir/../.." && python -m atlas.shared_rules
