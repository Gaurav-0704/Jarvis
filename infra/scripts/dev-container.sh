#!/usr/bin/env bash
# (Re)create the jarvis-dev container: the repo mounted at /src, the venv at
# /venv2 with the locked dev dependencies, on jarvis-dev-net with the test
# database container (jarvis-testdb). Safe to rerun; it replaces the container.
#   bash infra/scripts/dev-container.sh
set -euo pipefail
cd "$(dirname "$0")/../.."
docker network inspect jarvis-dev-net >/dev/null 2>&1 || docker network create jarvis-dev-net
docker build -f infra/docker/dev.Dockerfile -t jarvis-dev:local .
docker rm -f jarvis-dev >/dev/null 2>&1 || true
MSYS_NO_PATHCONV=1 docker run -d --name jarvis-dev --network jarvis-dev-net \
  -v "$(pwd):/src" jarvis-dev:local >/dev/null
MSYS_NO_PATHCONV=1 docker exec -w /src jarvis-dev bash infra/scripts/install-dev.sh /venv2/bin/python
echo "jarvis-dev ready (git $(docker exec jarvis-dev git --version | cut -d' ' -f3))"
