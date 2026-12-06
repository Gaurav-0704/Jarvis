#!/usr/bin/env bash
# Install the laptop host in one command (Phase 11 slice 1, #274; ADR 0039,
# owner decisions D1-D3). Run in a WSL shell (Ubuntu) or on Linux, from the
# repository checkout, with Docker running:
#   bash infra/laptop/install.sh
#
# What it does, in order (each step is safe to run again):
# 1. Checks what it needs: docker, docker compose v2, git; age (for backups)
#    and Tailscale on your devices are named if missing, not installed.
# 2. Writes ~/.jarvis/laptop.env from laptop.env.example with your tailnet
#    name (asked once; an existing file is never overwritten).
# 3. Builds the image locally from this checkout (no image registry).
# 4. Makes the secrets (init-secrets.sh): it asks for your own Anthropic key,
#    hidden; Enter leaves model calls off. Existing secrets are kept.
# 5. Starts the stack and waits until the core is healthy.
# 6. Runs the security self-audit and prints what is left to do.
#
# Nothing is published and no port is opened beyond 127.0.0.1 (rule 13): the
# phone reaches the laptop only through your own tailnet.
#
# For tests (throwaway everything): JARVIS_ENV_FILE, JARVIS_SECRETS_DIR,
# JARVIS_IMAGE, JARVIS_COMPOSE_ARGS ("-p name"), JARVIS_TAILNET_DOMAIN and
# JARVIS_INSTALL_NO_BUILD=1 (use an image that is already built).
set -euo pipefail
umask 077
cd "$(dirname "$0")"

ENV_FILE=$(realpath -m "${JARVIS_ENV_FILE:-$HOME/.jarvis/laptop.env}")
IMAGE=${JARVIS_IMAGE:-jarvis-core:laptop}
export JARVIS_IMAGE=$IMAGE
step() { printf '\n== %s\n' "$*"; }
die() { echo "install: $*" >&2; exit 1; }

# 1. Prerequisites
step "Checking what this needs"
command -v docker >/dev/null || die "docker not found: install Docker Desktop with the WSL backend (or Docker Engine on Linux)"
docker info >/dev/null 2>&1 || die "Docker isn't running: start Docker Desktop, then run this again"
docker compose version >/dev/null 2>&1 || die "docker compose v2 not found (it comes with Docker Desktop)"
command -v git >/dev/null || die "git not found: sudo apt install git"
command -v age >/dev/null || echo "note: age not found; backups need it: sudo apt install age"
case "$ENV_FILE" in
  /mnt/*) die "$ENV_FILE is on a Windows drive: keep ~/.jarvis inside WSL's own disk" ;;
esac

# 2. Settings file
step "Settings ($ENV_FILE)"
if [ -f "$ENV_FILE" ]; then
  echo "kept: $ENV_FILE exists (edit it by hand to change it)"
else
  domain=${JARVIS_TAILNET_DOMAIN:-}
  if [ -z "$domain" ]; then
    echo "Your tailnet's name: Tailscale admin console > DNS > Tailnet name, for example tail1234.ts.net."
    printf 'Tailnet name: ' >&2
    IFS= read -r domain || true
  fi
  [[ $domain =~ ^[a-z0-9-]+\.ts\.net$ ]] || die "that doesn't look like a tailnet name (tail1234.ts.net)"
  host=${JARVIS_TAILNET_HOSTNAME:-jarvis}
  [[ $host =~ ^[a-z0-9-]{1,63}$ ]] || die "JARVIS_TAILNET_HOSTNAME: lowercase letters, digits and - only"
  name="$host.$domain"
  mkdir -p "$(dirname "$ENV_FILE")"
  sed -e "s|jarvis\.example\.ts\.net|$name|g" laptop.env.example >"$ENV_FILE.tmp"
  if [ "$host" != jarvis ]; then
    printf '\nJARVIS_TAILNET_HOSTNAME=%s\n' "$host" >>"$ENV_FILE.tmp"
  fi
  mv "$ENV_FILE.tmp" "$ENV_FILE"
  echo "wrote $ENV_FILE for https://$name"
fi
# shellcheck disable=SC2206  # extra compose flags, split on spaces on purpose
COMPOSE=(docker compose -f compose.yaml --env-file "$ENV_FILE" ${JARVIS_COMPOSE_ARGS:-})

# 3. Image
step "Building the image from this checkout ($(git rev-parse --short HEAD))"
if [ "${JARVIS_INSTALL_NO_BUILD:-}" = 1 ]; then
  docker image inspect "$IMAGE" >/dev/null 2>&1 || die "JARVIS_INSTALL_NO_BUILD=1 but $IMAGE isn't built"
  echo "skipped (JARVIS_INSTALL_NO_BUILD=1)"
else
  "${COMPOSE[@]}" build core
fi

# 4. Secrets
step "Secrets"
JARVIS_SECRETS_DIR=${JARVIS_SECRETS_DIR:-$HOME/.jarvis/secrets} bash init-secrets.sh

# 5. Start
step "Starting the stack"
"${COMPOSE[@]}" up -d --wait --wait-timeout 300 core
echo "the core is healthy"

# 6. Self-audit
step "Security self-audit"
audit=0
"${COMPOSE[@]}" exec -T core python -m jarvis_core.selfaudit --no-probe || audit=$?
if [ "$audit" -ne 0 ]; then
  echo
  echo "Some checks failed. On a new install the backup check fails until the"
  echo "first backup (step 4 below); fix anything else it names first."
fi

cat <<EOF

== Next steps (infra/laptop/README.md has each one in full)
1. Tailscale: start the sidecar's login and approve the machine:
     ${COMPOSE[*]} up -d tailscale
     ${COMPOSE[*]} logs tailscale | grep -m1 https://login.tailscale.com
2. Copy every file in the secrets folder into your password manager (lost
   keys mean lost data). README: "First start", step 3.
3. Open https://<your jarvis name>/app/ on the laptop and create the first
   passkey; then link your phone (README: "Linking the phone").
4. Backups: set JARVIS_BACKUP_DIR and JARVIS_BACKUP_RECIPIENT in
   $ENV_FILE and schedule them (README: "Scheduled backups").
5. Optional: Gmail with your own Google OAuth client, emergency calls with
   your own Twilio account (docs/emergency-calls.md).
To update later: bash infra/laptop/update.sh <release tag>
EOF
