# Relay test rig image (#538): the relay, the laptop connector and the stand-in
# core, from the hash-locked services/relay lock. Test only, not a deployment
# image (owner decision D11: no VPS yet). Build context: repo root.
FROM python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY services/relay/requirements.txt /app/requirements.txt
COPY infra/requirements/build.txt /app/build-requirements.txt
RUN pip install --no-deps --require-hashes -r /app/requirements.txt -r /app/build-requirements.txt
COPY services/relay/ /app/services/relay/
COPY services/worker/ /app/services/worker/
RUN pip install --no-deps --no-build-isolation /app/services/relay /app/services/worker \
 && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin jarvis \
 && mkdir /shared && chown 10001:10001 /shared
USER 10001
