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
# data, ADR 0009):  docker run --rm --user 0 -v ~/.jarvis/secrets:/s:ro --entrypoint cat jarvis-core:laptop /s/<name>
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
put() { # name: write stdin to the file, never replacing one
  local name=$1
  if exists "$name"; then echo "kept $name"; cat >/dev/null; return; fi
  cat >"$DIR/.$name.tmp"
  mv "$DIR/.$name.tmp" "$DIR/$name"
  echo "made $name"
}
password() { (set +o pipefail; head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 40); }
key() { docker run --rm --entrypoint python "$IMAGE" -m jarvis_guardian.crypto generate; }

# Database passwords (printable ASCII, URL-safe: no escaping needed).
if ! exists postgres_password; then password | put postgres_password; fi
if ! exists app_role_password; then password | put app_role_password; fi
if ! exists migration_database_url; then
  printf 'postgresql://jarvis:%s@db:5432/jarvis' "$(cat "$DIR/postgres_password" 2>/dev/null || docker run --rm --user 0 -v "$DIR:/s:ro" --entrypoint cat "$IMAGE" /s/postgres_password)" | put migration_database_url
fi
if ! exists database_url; then
  printf 'postgresql://jarvis_app:%s@db:5432/jarvis' "$(cat "$DIR/app_role_password" 2>/dev/null || docker run --rm --user 0 -v "$DIR:/s:ro" --entrypoint cat "$IMAGE" /s/app_role_password)" | put database_url
fi

# Keyrings: "kid:base64key" (ADR 0009, ADR 0015).
for ring in encryption_keys name_hash_keys audit_keys; do
  if ! exists "$ring"; then printf 'k1:%s' "$(key)" | put "$ring"; fi
done

# Web push (VAPID) private key.
if ! exists vapid_private_key; then
  docker run --rm --entrypoint python "$IMAGE" -m jarvis_core.push generate-vapid | tr -d '\n' | put vapid_private_key
fi

# First-owner bootstrap token. After you register, empty the file (an empty
# file means unset) or leave it: registration closes once an owner exists.
if ! exists bootstrap_token; then password | put bootstrap_token; fi

# The Anthropic Console API key, typed hidden.
if ! exists anthropic_api_key; then
  printf 'Anthropic API key (input hidden, Enter to leave empty): ' >&2
  IFS= read -rs api_key || true
  echo >&2
  printf '%s' "$api_key" | put anthropic_api_key
  unset api_key
fi

# Owners and modes, through a container (no sudo).
docker run --rm --user 0 -v "$DIR:/s" --entrypoint sh "$IMAGE" -c "
  set -e
  for f in /s/*; do chown $CORE_UID:$CORE_UID \"\$f\"; chmod 0400 \"\$f\"; done
  chown $PG_UID:$PG_UID /s/postgres_password
"
echo "secrets ready in $DIR (owner-only, 0400). Copy each into your password manager."
