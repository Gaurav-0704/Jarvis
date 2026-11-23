#!/usr/bin/env bash
# Install locked dev tools, locked runtime deps, the locked build backend, and
# every first-party Python package (editable, no deps, no build isolation, so
# nothing unpinned is resolved) into the active Python. Used by CI and locally.
#   bash infra/scripts/install-dev.sh [python]
set -euo pipefail
PY="${1:-python}"
cd "$(dirname "$0")/../.."

reqs=(-r infra/requirements/dev.txt -r infra/requirements/build.txt)
for lock in services/*/requirements.txt; do
  [ -f "$lock" ] && reqs+=(-r "$lock")
done
"$PY" -m pip install --disable-pip-version-check -q --require-hashes "${reqs[@]}"

for pkg in packages/*/ services/*/ evals/*/; do
  if [ -f "$pkg/pyproject.toml" ]; then
    "$PY" -m pip install --disable-pip-version-check -q \
      --no-deps --no-build-isolation -e "$pkg"
  fi
done
