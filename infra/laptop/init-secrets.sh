#!/usr/bin/env bash
# Make the laptop host's secret files (#139, owner decision D5). Run once, in a
# WSL shell, as yourself:
#   bash infra/laptop/init-secrets.sh
#
# - Files go in $JARVIS_SECRETS_DIR (default ~/.jarvis/secrets, inside WSL's
#   ext4 disk, never on a Windows drive), one value per file.
# - Existing files are kept, so rerunning never replaces a key (a replaced
#   encryption key would make the data unreadable).
# - Nothing is printed: no value reaches the terminal or shell history.
# - The Anthropic API key is the one value you type (hidden). Leave it empty
#   to keep model calls off; fill the file later the same way.
# - Ownership is set through a short-lived container (the docker group is
#   already root-equivalent, so no sudo): the core's user 10001 owns its
#   files, Postgres's 999 owns its password, all mode 0400.
#
# Afterwards copy every file into your password manager (lost keys = lost
# data, ADR 0009) through the Windows clipboard, never the terminal: for
# each <name>, run this, paste into the password manager, then clear the
# clipboard (copy anything else):
#   docker run --rm --user 0 -v ~/.jarvis/secrets:/s:ro --entrypoint cat jarvis-core:laptop /s/<name> | clip.exe
set -euo pipefail
umask 077

DIR=${JARVIS_SECRETS_DIR:-$HOME/.jarvis/secrets}
IMAGE=${JARVIS_IMAGE:-jarvis-core:laptop}
CORE_UID=10001
PG_UID=999

case "$DIR" in
  /mnt/*) echo "refusing: $DIR is on a Windows drive (modes and owners don't hold there)" >&2; exit 1 ;;
esac
command -v docker >/dev/null || { echo "docker not found in this shell" >&2; exit 1; }
docker image inspect "$IMAGE" >/dev/null 2>&1 || {
  echo "image $IMAGE not found: build it first:" >&2
  echo "  docker compose -f infra/laptop/compose.yaml build" >&2
  exit 1
}

mkdir -p "$DIR"
chmod 0700 "$DIR"

exists() { [ -e "$DIR/$1" ]; }
die() { echo "init-secrets: $*" >&2; exit 1; }
# put NAME VALUE PATTERN: write VALUE (a shell variable, never a command
# argument) only if it matches PATTERN (an extended regex), and never over an
# existing file. A failed generator gives an empty or malformed value, which
# is refused here instead of being kept forever.
put() {
  local name=$1 value=$2 pattern=$3
  exists "$name" && return 0
  [[ $value =~ $pattern ]] || die "$name: generated value is empty or malformed; nothing written"
  printf '%s' "$value" >"$DIR/.$name.tmp"
  mv "$DIR/.$name.tmp" "$DIR/$name"
  echo "made $name"
}
read_secret() { # an existing secret (owned by 10001 or 999 after a first run)
  cat "$DIR/$1" 2>/dev/null || docker run --rm --user 0 -v "$DIR:/s:ro" --entrypoint cat "$IMAGE" "/s/$1"
}
password() { (set +o pipefail; head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 40); }
key() { docker run --rm --entrypoint python "$IMAGE" -m jarvis_guardian.crypto generate; }
PW='^[A-Za-z0-9]{40}$'
KEY='^k1:[A-Za-z0-9+/=_-]{40,}$'

# Database passwords (printable ASCII, URL-safe: no escaping needed).
put postgres_password "$(password)" "$PW"
put app_role_password "$(password)" "$PW"
if ! exists migration_database_url; then
  pg=$(read_secret postgres_password) || die "can't read postgres_password"
  put migration_database_url "postgresql://jarvis:$pg@db:5432/jarvis" '^postgresql://jarvis:[A-Za-z0-9]{40}@db:5432/jarvis$'
  unset pg
fi
if ! exists database_url; then
  app=$(read_secret app_role_password) || die "can't read app_role_password"
  put database_url "postgresql://jarvis_app:$app@db:5432/jarvis" '^postgresql://jarvis_app:[A-Za-z0-9]{40}@db:5432/jarvis$'
  unset app
fi

# Keyrings: "kid:base64key" (ADR 0009, ADR 0015).
for ring in encryption_keys name_hash_keys audit_keys; do
  exists "$ring" || put "$ring" "k1:$(key)" "$KEY"
done

# Web push (VAPID) private key (base64url).
if ! exists vapid_private_key; then
  vapid=$(docker run --rm --entrypoint python "$IMAGE" -m jarvis_core.push generate-vapid | tr -d '\n')
  put vapid_private_key "$vapid" '^[A-Za-z0-9_=-]{40,}$'
  unset vapid
fi

# First-owner bootstrap token. After you register, empty the file (an empty
# file means unset) or leave it: registration closes once an owner exists.
put bootstrap_token "$(password)" "$PW"

# The Anthropic Console API key, typed hidden. Empty is allowed (model calls
# stay off); anything else must look like a key (the core checks it again).
if ! exists anthropic_api_key; then
  printf 'Anthropic API key (input hidden, Enter to leave empty): ' >&2
  IFS= read -rs api_key || true
  echo >&2
  put anthropic_api_key "$api_key" '^(|sk-ant-[A-Za-z0-9_-]{30,})$'
  unset api_key
fi

# Google OAuth client secret (Phase 3): empty means Google stays off. Fill it
# later with: bash infra/laptop/set-secret.sh google_client_secret
put google_client_secret "" '^$'

# The token the core and the redaction sidecar share (#155, ADR 0033).
put redactor_token "$(password)" "$PW"
# The token the core and the embedding sidecar share (Phase 13.1b, ADR 0046).
put embedder_token "$(password)" "$PW"
# Twilio API key secret (Phase 8, emergency calls): empty means no calls.
# Fill it later with: bash infra/laptop/set-secret.sh twilio_api_key_secret
put twilio_api_key_secret "" '^$'

# Owners and modes, through a container (no sudo).
docker run --rm --user 0 -v "$DIR:/s" --entrypoint sh "$IMAGE" -c "
  set -e
  for f in /s/*; do chown $CORE_UID:$CORE_UID \"\$f\"; chmod 0400 \"\$f\"; done
  chown $PG_UID:$PG_UID /s/postgres_password
"
echo "secrets ready in $DIR (owner-only, 0400). Copy each into your password manager via clip.exe (see the top of this script)."
