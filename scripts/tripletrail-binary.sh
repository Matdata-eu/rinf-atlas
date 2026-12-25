#!/usr/bin/env bash
# Put the `tripletrail` binary of a published image on this machine without Docker, for the
# worker and api tests and for a local stack (CI copies it with `docker cp`; see CONTRIBUTING.md).
# Usage: scripts/tripletrail-binary.sh [<version>] [<directory>]
# Defaults: the version docker-compose.yml uses, /usr/local/bin. Linux amd64; needs curl and jq.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
version="${1:-$(grep -oE 'matdata-eu/tripletrail:[^}"[:space:]]*' "$here/docker-compose.yml" | head -n1 | cut -d: -f2 | tr -d '-')}"
dir="${2:-/usr/local/bin}"
image=matdata-eu/tripletrail
accept="application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
token="$(curl -fsS "https://ghcr.io/token?scope=repository:$image:pull" | jq -r .token)"
get() { curl -fsSL -H "Authorization: Bearer $token" -H "Accept: $accept" "https://ghcr.io/v2/$image/$1"; }

manifest="$(get "manifests/$version" | jq -r '[.manifests[] | select(.platform.os == "linux" and .platform.architecture == "amd64")][0].digest')"
for layer in $(get "manifests/$manifest" | jq -r '.layers[].digest'); do
  get "blobs/$layer" > "$tmp/layer"
  tar -tf "$tmp/layer" > "$tmp/files" 2>/dev/null || continue
  if grep -qx 'usr/local/bin/tripletrail' "$tmp/files"; then
    tar -xf "$tmp/layer" -C "$tmp" usr/local/bin/tripletrail
    install -D -m 755 "$tmp/usr/local/bin/tripletrail" "$dir/tripletrail"
    "$dir/tripletrail" --version
    exit 0
  fi
done
echo "no tripletrail binary found in $image:$version" >&2
exit 1
