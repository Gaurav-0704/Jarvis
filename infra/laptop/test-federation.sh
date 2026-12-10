#!/usr/bin/env bash
# The second test instance for the Phase 10 live gate (slice 4f, owner
# decision D9). Run in WSL, from the repo, after the live stack is built:
#
#   JARVIS_PEER_TAILNET=<second tailnet>.ts.net bash infra/laptop/test-federation.sh up
#   bash infra/laptop/test-federation.sh logins    # the two sign-in links
#   bash infra/laptop/test-federation.sh status
#   bash infra/laptop/test-federation.sh down      # stop, keep its data
#   bash infra/laptop/test-federation.sh wipe      # delete it all, after the gate
#
# It is a second Compose project, "jarvis-b", from the same compose.yaml plus
# compose.peer.yaml, with its own database volume, secrets folder
# (~/.jarvis-b, throwaway: never your real ~/.jarvis), identity keys,
# tailnet nodes (jarvis-b and jarvis-b-fed), subnet and test owner. Nothing
# of the live stack is read or changed, except that its laptop.env is read
# to refuse the same tailnet.
#
# It must be on a SECOND tailnet (a second free Tailscale account): each
# instance refuses a peer on its own tailnet ("own_tailnet", the guard
# against an invite that points into your own network). So the gate also
# exercises the real path between two people: node sharing both ways.
#
# Same images as the live stack (jarvis-core:laptop, jarvis-redactor:laptop)
# and the same local redaction model, read-only. About 1 GB more memory
# while it runs. No cost.
set -euo pipefail
# The peer's folder as an absolute path, resolved once, before the cd below:
# a relative JARVIS_PEER_HOME means the caller's folder, and an absolute path
# can never be read by docker as a named volume (wipe mounts it).
PEER=$(realpath -m "${JARVIS_PEER_HOME:-$HOME/.jarvis-b}")
SELF=$(realpath "$0")
cd "$(dirname "$SELF")"

PROJECT=jarvis-b
PREFIX=172.30.50 # live 172.30.47, stack test .48, install test .49, relay rig .53
PORT=8001        # 127.0.0.1 only, like the live core's 8000
APP_NODE=jarvis-b
FED_NODE=jarvis-b-fed
LIVE=$HOME/.jarvis
IMAGE=${JARVIS_IMAGE:-jarvis-core:laptop}
REDACTOR_IMAGE=${JARVIS_REDACTOR_IMAGE:-jarvis-redactor:laptop}
ENV_FILE=$PEER/laptop.env

die() {
  echo "test-federation: $*" >&2
  exit 1
}
usage() {
  sed -n '2,10p' "$SELF" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

# The peer's folder is never the live one, nor inside it, nor on a Windows
# drive (modes and owners don't hold there).
check_home() {
  local peer live
  peer=$(realpath -m "$PEER")
  peer=${peer%/} # "/" becomes "", which then contains the live folder below
  live=$(realpath -m "$LIVE")
  case "$peer/" in
    /mnt/*) die "refusing: $PEER is on a Windows drive" ;;
    "$live/"*) die "refusing: $PEER is the live instance's folder" ;;
  esac
  case "$live/" in
    "$peer/"*) die "refusing: $PEER contains the live instance's folder" ;;
  esac
}

# A second tailnet, not the live one: the executor and pairing refuse a peer
# on the instance's own tailnet (own_tailnet).
check_tailnet() {
  local tailnet=$1 live_rp
  [[ $tailnet =~ ^[a-z0-9-]+\.ts\.net$ ]] \
    || die "JARVIS_PEER_TAILNET must be a tailnet name like tail5678.ts.net (Tailscale admin console > DNS)"
  # Fail closed: without the live tailnet's name there is no way to tell the
  # two apart, so nothing starts.
  [ -r "$LIVE/laptop.env" ] \
    || die "refusing: can't read $LIVE/laptop.env, so can't check $tailnet isn't the live instance's tailnet (set up the live stack first)"
  live_rp=$(sed -n 's/^JARVIS_RP_ID=//p' "$LIVE/laptop.env" | tr -d '"\r' | head -1)
  [[ $live_rp =~ ^[a-z0-9-]+\.[a-z0-9-]+\.ts\.net$ ]] \
    || die "refusing: $LIVE/laptop.env has no JARVIS_RP_ID=<name>.<tailnet>.ts.net, so can't check $tailnet isn't the live instance's tailnet"
  case "$live_rp" in
    *".$tailnet")
      die "refusing: $tailnet is the live instance's tailnet. Each instance refuses a peer on its own tailnet (own_tailnet), so the second instance needs a second Tailscale account and its own tailnet."
      ;;
  esac
}

# The two serve configs for this instance's subnet, from the shipped ones,
# then the sidecars' own checks, as at their start.
serve_config() {
  local dir=$1
  mkdir -p "$dir"
  sed "s#http://172\.30\.47\.3:8000#http://$PREFIX.3:8000#g" tailscale/serve.json >"$dir/serve.json"
  sed "s#http://172\.30\.47\.3:8000#http://$PREFIX.3:8000#g" tailscale/serve-fed.json >"$dir/serve-fed.json"
  JARVIS_TAILNET_PREFIX=$PREFIX TS_SERVE_CONFIG=$dir/serve.json TS_CHECK_ONLY=1 \
    sh tailscale/check-serve.sh >/dev/null
  JARVIS_TAILNET_PREFIX=$PREFIX TS_SERVE_CONFIG=$dir/serve-fed.json TS_CHECK_ONLY=1 \
    sh tailscale/check-serve-fed.sh >/dev/null
}

# Whether $PEER holds this instance's env file (its own subnet marker).
mine() {
  [ -r "$ENV_FILE" ] && grep -qx "JARVIS_TAILNET_PREFIX=$PREFIX" "$ENV_FILE"
}

write_env() {
  local tailnet=$1
  if [ -e "$ENV_FILE" ]; then
    mine \
      || die "refusing: $ENV_FILE isn't the second instance's (no JARVIS_TAILNET_PREFIX=$PREFIX)"
    grep -qx "JARVIS_RP_ID=$APP_NODE.$tailnet" "$ENV_FILE" \
      || die "$ENV_FILE is for another tailnet; run 'wipe' first to start again"
    return 0
  fi
  umask 077
  cat >"$ENV_FILE" <<EOF
# The second test instance (test-federation.sh). Not secret; the secrets
# are files in $PEER/secrets.
JARVIS_RP_ID=$APP_NODE.$tailnet
JARVIS_ALLOWED_ORIGINS=["https://$APP_NODE.$tailnet"]
JARVIS_VAPID_SUBJECT=https://$APP_NODE.$tailnet
JARVIS_FEDERATION_ORIGIN=https://$FED_NODE.$tailnet
JARVIS_TAILNET_HOSTNAME=$APP_NODE
JARVIS_FED_HOSTNAME=$FED_NODE
JARVIS_TAILNET_PREFIX=$PREFIX
JARVIS_CORE_PORT=$PORT
JARVIS_SECRETS_DIR=$PEER/secrets
JARVIS_BACKUP_DIR=$PEER/backups
JARVIS_PEER_SERVE_DIR=$PEER/tailscale
JARVIS_IMAGE=$IMAGE
JARVIS_REDACTOR_IMAGE=$REDACTOR_IMAGE
# Google (optional, for the meeting step): see docs/phases/phase-10.md.
JARVIS_GOOGLE_CLIENT_ID=
JARVIS_GOOGLE_REDIRECT_URI=
EOF
}

# Compose prefers the shell's variables to --env-file, so every JARVIS_
# variable the shell exports (for the live stack or another rig) is dropped,
# and the ones that keep this instance apart from the live stack are set
# here as well.
compose() {
  [ -r "$ENV_FILE" ] || die "no second instance yet: run 'up' first"
  mine || die "refusing: $ENV_FILE isn't the second instance's (no JARVIS_TAILNET_PREFIX=$PREFIX)"
  local drop=() name
  for name in $(compgen -e); do
    case "$name" in
      JARVIS_MODELS_DIR) ;; # the one shared path: the redaction model, read-only
      JARVIS_*) drop+=(-u "$name") ;;
    esac
  done
  env "${drop[@]}" \
    JARVIS_SECRETS_DIR="$PEER/secrets" JARVIS_BACKUP_DIR="$PEER/backups" \
    JARVIS_PEER_SERVE_DIR="$PEER/tailscale" JARVIS_TAILNET_PREFIX="$PREFIX" \
    JARVIS_CORE_PORT="$PORT" JARVIS_TAILNET_HOSTNAME="$APP_NODE" \
    JARVIS_FED_HOSTNAME="$FED_NODE" \
    docker compose -f compose.yaml -f compose.peer.yaml --env-file "$ENV_FILE" \
    -p "$PROJECT" --profile federation "$@"
}

healthy() {
  for _ in $(seq 90); do
    curl -fsS "http://127.0.0.1:$PORT/health" 2>/dev/null | grep -q '"status":"ok"' && return 0
    sleep 1
  done
  return 1
}

logins() {
  local service link
  [ -r "$ENV_FILE" ] || die "no second instance yet: run 'up' first"
  for service in tailscale tailscale-fed; do
    link=$(compose logs --no-color "$service" 2>/dev/null | grep -Eo 'https://login\.tailscale\.com/[^[:space:]]+' | tail -1 || true)
    if [ -n "$link" ]; then
      echo "$service: $link"
    else
      echo "$service: no sign-in link (already signed in, or not started yet)"
    fi
  done
}

up() {
  check_home
  local tailnet=${JARVIS_PEER_TAILNET:-}
  if [ -z "$tailnet" ] && [ -r "$ENV_FILE" ]; then
    tailnet=$(sed -n "s/^JARVIS_RP_ID=$APP_NODE\.//p" "$ENV_FILE" | head -1)
  fi
  [ -n "$tailnet" ] || die "set JARVIS_PEER_TAILNET=<second tailnet>.ts.net (Tailscale admin console > DNS, on the second account)"
  check_tailnet "$tailnet"
  command -v docker >/dev/null || die "docker not found in this shell"
  docker image inspect "$IMAGE" >/dev/null 2>&1 || die "image $IMAGE not found: build the live stack first"
  docker image inspect "$REDACTOR_IMAGE" >/dev/null 2>&1 || die "image $REDACTOR_IMAGE not found: build the live stack first"
  mkdir -p "$PEER/backups"
  chmod 0700 "$PEER"
  write_env "$tailnet"
  # Throwaway secrets for this instance only. It asks for an Anthropic API
  # key: Enter leaves it empty (the peer's message reader then stays off).
  JARVIS_SECRETS_DIR=$PEER/secrets JARVIS_IMAGE=$IMAGE bash init-secrets.sh
  serve_config "$PEER/tailscale"
  compose up -d
  healthy || {
    compose logs --no-color --tail 40 core migrate >&2 || true
    die "the second instance's core didn't become healthy on 127.0.0.1:$PORT"
  }
  echo "jarvis-b is up: core healthy on 127.0.0.1:$PORT."
  echo "Next: sign both nodes in to the SECOND Tailscale account (docs/phases/phase-10.md, Your checks):"
  logins
}

wipe() {
  check_home
  [ -r "$ENV_FILE" ] || die "nothing to wipe at $PEER"
  mine || die "refusing: $PEER isn't the second instance's folder (its laptop.env has no JARVIS_TAILNET_PREFIX=$PREFIX)"
  local answer
  printf 'Delete the second instance (its database, secrets, keys and tailnet state in %s)? Type %s: ' "$PEER" "$PROJECT" >&2
  IFS= read -r answer || true
  [ "$answer" = "$PROJECT" ] || die "not wiped"
  compose down -v --remove-orphans
  # Its files are owned by the containers' users (10001, 999): remove them
  # through a short-lived container, as init-secrets.sh sets them.
  docker run --rm --user 0 -v "$PEER:/p" --entrypoint find "$IMAGE" /p -mindepth 1 -delete
  rmdir "$PEER"
  echo "wiped. Remove jarvis-b and jarvis-b-fed in the second account's admin console, and the shares of your nodes with it."
}

case "${1:-}" in
  up) up ;;
  logins) logins ;;
  status)
    compose ps
    if curl -fsS "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then
      echo "core healthy on 127.0.0.1:$PORT"
    else
      echo "core not answering on 127.0.0.1:$PORT"
    fi
    ;;
  down) compose down ;;
  wipe) wipe ;;
  # For the repo tests: write and check the serve configs into a folder.
  serve-config) serve_config "${2:?serve-config needs a folder}" ;;
  *) usage ;;
esac
