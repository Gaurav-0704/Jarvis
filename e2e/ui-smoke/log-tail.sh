#!/usr/bin/env bash
# Show the tail of the UI smoke core's logs, only after checking them for this
# run's secrets (the list run-core.sh wrote to .state/secrets, mode 0600).
# A log that holds one is not shown and the script fails; no secret is printed.
# The core may still be running, so each log is copied first and only the
# copy is checked and shown: nothing written after the check is printed.
#
#   bash e2e/ui-smoke/log-tail.sh [lines] [extra log ...]
set -uo pipefail
cd "$(dirname "$0")/../.."
LINES=${1:-60}
shift || true
STATE=e2e/ui-smoke/.state
logs=("$STATE/core.log" "$STATE/migrate.log" "$@")
if [ ! -s "$STATE/secrets" ]; then
  echo "no secrets list from run-core.sh: not showing any log"
  exit 1
fi
SNAP=$(umask 077 && mktemp -d) || exit 1
trap 'rm -rf "$SNAP"' EXIT
names=()
clean=1
i=0
for log in "${logs[@]}"; do
  [ -f "$log" ] || continue
  i=$((i + 1))
  copy="$SNAP/$i"
  if ! cp "$log" "$copy"; then
    echo "FAIL  could not copy $(basename "$log"): not shown"
    clean=0
    continue
  fi
  # A copy taken while the core writes can end partway through a line: half
  # a secret that grep -F can't match but tail would print. Drop a last line
  # with no newline before checking or showing anything.
  if [ -s "$copy" ] && [ -n "$(tail -c 1 "$copy")" ]; then
    if ! sed -i '$d' "$copy"; then
      echo "FAIL  could not trim $(basename "$log"): not shown"
      clean=0
      continue
    fi
  fi
  # -F: fixed strings; -f: one per line from the list. Exit 1 is the only
  # clean answer: 0 is a match, anything else (an unreadable file) a failure.
  # Only the log's name is reported, never the matching line.
  grep -qF -f "$STATE/secrets" "$copy"
  case $? in
    1) names+=("$copy:$(basename "$log")") ;;
    0) echo "FAIL  $(basename "$log") contains a generated secret: not shown"; clean=0 ;;
    *) echo "FAIL  could not check $(basename "$log"): not shown"; clean=0 ;;
  esac
done
[ "$clean" = 1 ] || exit 1
for entry in "${names[@]}"; do
  echo "--- last $LINES lines of ${entry##*:} (checked for this run's secrets) ---"
  tail -n "$LINES" "${entry%%:*}"
done
