# Cloud core image. Build from the repo root:
#   docker build -f services/core/Dockerfile -t jarvis-core .
# Base image pinned by digest (python:3.13-slim). Dependabot does not track
# Dockerfiles yet; bump the digest deliberately.
FROM python@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90 AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Locked third-party dependencies first (better layer caching).
COPY services/core/requirements.txt /app/requirements.txt
RUN pip install --no-deps -r /app/requirements.txt

# First-party packages, installed without pulling anything unpinned.
COPY packages/ /app/packages/
COPY services/core/ /app/services/core/
RUN set -eu; \
    for pkg in /app/packages/*/; do \
      if [ -f "$pkg/pyproject.toml" ]; then pip install --no-deps "$pkg"; fi; \
    done; \
    pip install --no-deps /app/services/core

RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin jarvis
USER 10001

EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn jarvis_core.app:create_app --factory --host 0.0.0.0 --port ${PORT:-8000} --no-server-header --proxy-headers --forwarded-allow-ips=${FORWARDED_ALLOW_IPS:-127.0.0.1}"]
