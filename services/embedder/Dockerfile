# The local embedding model sidecar (Phase 13.1b, ADR 0046). Build context:
# repo root. Only the model's runtime (onnxruntime, tokenizers, numpy),
# hash-locked. The model itself is NOT in the image: it is mounted read-only
# from outside git (infra/embedder/fetch-models.sh) and checked against
# pinned SHA-256 values at every start. Runs as 10001 on an internal network
# with no route out.
FROM python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY services/embedder/requirements.txt /app/requirements.txt
COPY infra/requirements/build.txt /app/build-requirements.txt
RUN pip install --no-deps --require-hashes -r /app/requirements.txt -r /app/build-requirements.txt
COPY services/embedder/ /app/services/embedder/
RUN pip install --no-deps --no-build-isolation /app/services/embedder \
 && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin embedder
USER 10001
ENV EMBEDDER_MODEL_DIR=/models
EXPOSE 8080
CMD ["python", "-m", "jarvis_embedder"]
