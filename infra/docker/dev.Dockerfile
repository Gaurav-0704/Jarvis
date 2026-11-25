# Dev container for running the Python checks on a laptop (BUILD_STATE:
# Windows Smart App Control blocks the native cbor2 DLL, so checks run in
# Linux). Same base image as services/core, by digest, plus git (the
# migration tests use it). Build and start it with infra/scripts/dev-container.sh.
FROM python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90

# Debian trixie package, pinned to the exact version.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
       git=1:2.47.3-0+deb13u1 \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory /src

RUN python -m venv /venv2
WORKDIR /src
CMD ["sleep", "infinity"]
