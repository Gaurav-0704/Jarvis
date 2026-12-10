#!/usr/bin/env bash
# Show the tail of the UI smoke core's logs, only after checking them for this
# run's secrets (the list run-core.sh wrote to .state/secrets, mode 0600).
# A log that holds one is not shown and the script fails; no secret is printed.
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
clean=1
for log in "${logs[@]}"; do
  [ -f "$log" ] || continue
  # -F: fixed strings; -f: one per line from the list. Only the log's name
  # is reported, never the matching line.
  if grep -qF -f "$STATE/secrets" "$log"; then
    echo "FAIL  $(basename "$log") contains a generated secret: not shown"
    clean=0
  fi
done
[ "$clean" = 1 ] || exit 1
for log in "${logs[@]}"; do
  [ -f "$log" ] || continue
  echo "--- last $LINES lines of $(basename "$log") (checked for this run's secrets) ---"
  tail -n "$LINES" "$log"
done
