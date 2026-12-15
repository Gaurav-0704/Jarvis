#!/usr/bin/env bash
# Bring the laptop stack back after a reboot (#608). Run in WSL, normally by
# the Windows logon task from schedule-autostart.ps1:
#   bash infra/laptop/autostart.sh
#   bash infra/laptop/autostart.sh --dry-run   # only says what it would start
#
# Why this exists: every long-running service has `restart: unless-stopped`,
# but when Docker Desktop starts it restarts them before WSL has shared the
# distro's bind mounts again. runc then fails each start ("failed to fulfil
# mount request: ... docker-desktop-bind-mounts/...: no such file or
# directory", exit 127) and Docker never retries a container that failed to
# start. A start sent from inside the WSL distro works, because that shares
# the mounts again.
#
# What it does, and nothing more:
# 1. Waits for Docker (Docker Desktop may start after you sign in).
# 2. Finds the containers of the jarvis-laptop project that Docker meant to
#    restart but couldn't: restart policy unless-stopped or always, not
#    running, and a start error recorded. A container you stopped yourself
#    has no start error and is left alone.
# 3. Starts them with `docker start` in the order compose.yaml needs: the
#    database, the redactor (the core's model calls need it), the core, then
#    the rest (the tailnet sidecars depend on the core). It waits for each one
#    with a health check to be healthy. A start is retried a few times, since the
#    mounts can take a moment. Nothing is recreated, rebuilt or reconfigured,
#    so it doesn't matter which checkout this runs from.
#
# It logs what it did, with times, to ~/.jarvis/autostart.log (container
# names and Docker's messages only; no secret is ever read here).
# Exit code: 0 when nothing was needed or every start worked; 1 when a start
# still failed; 2 when Docker never came up.
#
# Settings (seconds; for tests too): JARVIS_AUTOSTART_WAIT (600, how long to
# wait for Docker), JARVIS_AUTOSTART_SETTLE (15, a pause so Docker finishes
# its own restarts first), JARVIS_AUTOSTART_TRIES (5) and
# JARVIS_AUTOSTART_RETRY_SLEEP (10), JARVIS_AUTOSTART_LOG,
# JARVIS_COMPOSE_PROJECT (jarvis-laptop).
set -uo pipefail
umask 077

DRY=0
case "${1:-}" in
  "") ;;
  --dry-run) DRY=1 ;;
  *) echo "usage: autostart.sh [--dry-run]" >&2; exit 2 ;;
esac

PROJECT=${JARVIS_COMPOSE_PROJECT:-jarvis-laptop}
WAIT=${JARVIS_AUTOSTART_WAIT:-600}
SETTLE=${JARVIS_AUTOSTART_SETTLE:-15}
TRIES=${JARVIS_AUTOSTART_TRIES:-5}
RETRY_SLEEP=${JARVIS_AUTOSTART_RETRY_SLEEP:-10}
LOG=${JARVIS_AUTOSTART_LOG:-$HOME/.jarvis/autostart.log}
for n in "$WAIT" "$SETTLE" "$TRIES" "$RETRY_SLEEP"; do
  [[ "$n" =~ ^[0-9]+$ ]] || { echo "autostart: settings must be whole numbers" >&2; exit 2; }
done
[[ "$PROJECT" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || { echo "autostart: unexpected project name" >&2; exit 2; }

mkdir -p "$(dirname "$LOG")"
say() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" | tee -a "$LOG"; }

# 1. Docker
waited=0
until docker info >/dev/null 2>&1; do
  if [ "$waited" -ge "$WAIT" ]; then
    say "Docker did not come up within ${WAIT}s; nothing started. Start Docker Desktop, then run this again."
    exit 2
  fi
  sleep 5
  waited=$((waited + 5))
done
sleep "$SETTLE"

# 2. What Docker couldn't restart. One line per container:
#    name|service|running|policy|failed
mapfile -t ids < <(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT")
if [ "${#ids[@]}" -eq 0 ]; then
  say "no $PROJECT containers here; nothing to do (is the laptop host installed?)"
  exit 0
fi
FORMAT='{{.Name}}|{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Running}}|{{.HostConfig.RestartPolicy.Name}}|{{if .State.Error}}failed{{end}}'
declare -A todo=()
while IFS='|' read -r name service running policy failed; do
  name=${name#/}
  [ "$running" = false ] || continue
  case "$policy" in unless-stopped | always) ;; *) continue ;; esac
  [ "$failed" = failed ] || continue
  todo[$service]=$name
done < <(docker inspect -f "$FORMAT" "${ids[@]}")
# The folder the stack was started from (e.g. ~/jarvis-host/infra/laptop).
# Not here means this is another WSL distro than the one that owns the
# mounts, and a start from it can't share them again.
wd=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "${ids[0]}" 2>/dev/null)
if [ -n "$wd" ] && [ ! -d "$wd" ]; then
  say "warning: the stack was started from $wd, which this WSL distro (${WSL_DISTRO_NAME:-unknown}) doesn't have; register the task with -Distro set to the distro that runs the stack"
fi
if [ "${#todo[@]}" -eq 0 ]; then
  say "every $PROJECT container Docker should run is running (or was stopped by you); nothing to do"
  exit 0
fi

# 3. Start them in the order compose.yaml needs (Compose's depends_on labels
# can't be used: a `--no-deps` recreate leaves them empty): db, redactor,
# core, then the rest, which depend on the core (tailscale, tailscale-fed).
FIRST=(db redactor core)
order=()
for s in "${FIRST[@]}"; do
  [ -n "${todo[$s]:-}" ] && order+=("$s")
done
for s in $(printf '%s\n' "${!todo[@]}" | sort); do
  case " ${FIRST[*]} " in *" $s "*) ;; *) order+=("$s") ;; esac
done

start() {  # start one container, retrying while the mounts come back
  local name=$1 try out
  for try in $(seq "$TRIES"); do
    if out=$(docker start "$name" 2>&1); then
      say "started $name"
      return 0
    fi
    say "starting $name failed (try $try of $TRIES): $out"
    [ "$try" -lt "$TRIES" ] && sleep "$RETRY_SLEEP"
  done
  return 1
}
healthy() {  # wait up to two minutes for a container with a health check
  local name=$1 status
  for _ in $(seq 60); do
    status=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$name" 2>/dev/null)
    case "$status" in healthy | "") return 0 ;; esac
    sleep 2
  done
  say "$name is not healthy yet; starting the rest anyway"
}

if [ "$DRY" = 1 ]; then
  for s in "${order[@]}"; do say "would start ${todo[$s]}"; done
  exit 0
fi
failed=0
for s in "${order[@]}"; do
  if start "${todo[$s]}"; then
    healthy "${todo[$s]}"
  else
    failed=1
  fi
done
if [ "$failed" = 1 ]; then
  # From the stack's own folder, never this checkout (its compose.yaml may
  # be newer).
  say "some containers did not start; in WSL run: cd ${wd:-~/jarvis-host/infra/laptop} && docker compose -f compose.yaml --env-file ~/.jarvis/laptop.env up -d"
  exit 1
fi
say "the laptop stack is back"
