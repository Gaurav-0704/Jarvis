# Cloud core image. Build from the repo root:
#   docker build -f services/core/Dockerfile -t jarvis-core .

# --- Stage 1: the web app (#33, ADR 0005). Exported with a same-origin API
# URL and checked for secrets/env values before it can enter the image.
# Pinned by tag + digest (Dependabot stays on the 24-slim line).
FROM node:24-slim@sha256:dc26ae92c9fb15cf6b1d63e20f0944b2efe0f115b20e00be48fb23fceb061c54 AS web
WORKDIR /web
COPY apps/mobile/package.json apps/mobile/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY apps/mobile/ ./
ENV EXPO_PUBLIC_API_URL=same-origin \
    EXPO_NO_TELEMETRY=1
RUN npx --no-install expo export --platform web --output-dir /web/dist \
 && node scripts/check-bundle.mjs /web/dist --same-origin \
 && node scripts/compress-web.mjs /web/dist

# --- Stage 2: the core service.
# Base image pinned by tag + digest. The tag keeps Dependabot on 3.13-slim
# (a bare digest let it propose Python 3.15, PR #21); the digest keeps builds
# reproducible.
FROM python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90 AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Locked third-party dependencies and the locked build backend first.
COPY services/core/requirements.txt /app/requirements.txt
COPY infra/requirements/build.txt /app/build-requirements.txt
RUN pip install --no-deps --require-hashes -r /app/requirements.txt -r /app/build-requirements.txt

# First-party packages: no dependency resolution and no build isolation, so
# nothing unpinned is fetched during the build.
COPY packages/ /app/packages/
COPY services/core/ /app/services/core/
COPY services/executor/ /app/services/executor/
RUN set -eu; \
    for pkg in /app/packages/*/; do \
      if [ -f "$pkg/pyproject.toml" ]; then \
        pip install --no-deps --no-build-isolation "$pkg"; \
      fi; \
    done; \
    pip install --no-deps --no-build-isolation /app/services/core;     pip install --no-deps --no-build-isolation /app/services/executor

# The static web app, served at /app/ (public files, no data).
COPY --from=web /web/dist /app/web
ENV JARVIS_WEB_DIR=/app/web

# Group 10001 too, so both start paths run as 10001:10001 (#116): the
# default path takes USER's group, the root path setpriv's --regid=10001.
RUN groupadd --system --gid 10001 jarvis \
    && useradd --system --uid 10001 --gid 10001 --no-create-home \
       --shell /usr/sbin/nologin jarvis \
    && install -d -o 10001 -g 10001 -m 0700 /var/lib/jarvis/audit
# /var/lib/jarvis/audit: the laptop host's checkpoint volume (#136). A new
# Docker named volume takes this owner and mode, so no root start is needed.
# Drops root to 10001 if the platform starts the container as root (a volume
# for the audit checkpoints, #18); otherwise runs the command as is.
COPY services/core/entrypoint.sh /usr/local/bin/jarvis-entrypoint
RUN chmod 0755 /usr/local/bin/jarvis-entrypoint
USER 10001:10001
ENTRYPOINT ["/usr/local/bin/jarvis-entrypoint"]

EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn jarvis_core.app:create_app --factory --host 0.0.0.0 --port ${PORT:-8000} --no-server-header --proxy-headers --forwarded-allow-ips=${FORWARDED_ALLOW_IPS:-127.0.0.1}"]
