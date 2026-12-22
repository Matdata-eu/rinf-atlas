#!/usr/bin/env bash
# Sets up SSH to the production server for .github/workflows/deploy.yml: writes the key from
# $KEY, checks the server's host keys against deploy/server/host-keys.sha256 and writes an
# ~/.ssh/config entry `server` for $HOST and $USER_. Stops when the key is unusable or a host key
# does not match the pinned one. Run from the repository root.
set -euo pipefail
: "${HOST:?}" "${USER_:?}"
[ -n "${KEY:-}" ] || { echo "::error::secret DEPLOY_SSH_KEY is not set (environment production)"; exit 1; }
install -d -m 700 ~/.ssh
# Without Windows line ends (a key pasted from a Windows editor has them, and ssh then
# says "error in libcrypto"), with the final newline ssh needs.
printf '%s\n' "$KEY" | tr -d '\r' > ~/.ssh/deploy && chmod 600 ~/.ssh/deploy
if ! err=$(ssh-keygen -y -P '' -f ~/.ssh/deploy 2>&1 >/dev/null); then
  # Shape only, never the key: first line, number of lines, encrypted or not.
  echo "secret: $(wc -l < ~/.ssh/deploy) lines, first line: $(head -1 ~/.ssh/deploy | grep -E '^-----BEGIN [A-Z ]+-----$' || echo '(not a BEGIN line)')"
  grep -q ENCRYPTED ~/.ssh/deploy && echo "secret: the key is encrypted (has a passphrase)"
  echo "ssh-keygen: $err"
  echo "::error::DEPLOY_SSH_KEY is not a usable private key: paste the whole private key file (OpenSSH or PEM, BEGIN to END line), without a passphrase; not a PuTTY .ppk or a .pub"
  exit 1
fi
ssh-keyscan -T 15 "$HOST" 2>/dev/null | grep -v '^#' > scanned || true
[ -s scanned ] || { echo "::error::no host keys from $HOST"; exit 1; }
: > ~/.ssh/known_hosts
while read -r line; do
  type=$(echo "$line" | awk '{print $2}')
  fp=$(echo "$line" | ssh-keygen -lf - | awk '{print $2}')
  want=$(awk -v t="$type" '$1 == t {print $2}' deploy/server/host-keys.sha256)
  if [ -z "$want" ]; then echo "skipping unpinned $type key"; continue; fi
  [ "$fp" = "$want" ] || { echo "::error::$type host key is $fp, pinned $want"; exit 1; }
  echo "$line" >> ~/.ssh/known_hosts
done < scanned
rm -f scanned
[ -s ~/.ssh/known_hosts ] || { echo "::error::no scanned key matches deploy/server/host-keys.sha256"; exit 1; }
echo "verified: $(awk '{print $2}' ~/.ssh/known_hosts | xargs)"
cat > ~/.ssh/config <<CONF
Host server
  HostName $HOST
  User $USER_
  IdentityFile ~/.ssh/deploy
  IdentitiesOnly yes
  StrictHostKeyChecking yes
  ServerAliveInterval 30
CONF
