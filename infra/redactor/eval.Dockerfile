# Evaluation only (#155, owner decision D3): scores candidate local redaction
# models on the DLP eval. Never shipped. Packages are fetched while building;
# the container then runs with --network none, models mounted read-only from
# outside git (pinned by SHA-256 in infra/redactor/models.sha256).
#   docker build -f infra/redactor/eval.Dockerfile -t jarvis-redactor-eval .
#   docker run --rm --network none -v <models>:/models:ro -v <repo>:/src:ro \
#     -e PYTHONPATH=/src/packages/guardian/src jarvis-redactor-eval \
#     python /src/evals/dlp/model_eval.py
FROM python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
# Pinned to the versions the ADR 0033 numbers were measured with. torch's CPU
# build isn't on PyPI, so this image can't be hash-locked; eval only.
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu \
      torch==2.15.0+cpu \
 && pip install --no-cache-dir onnxruntime==1.32.0 tokenizers==0.23.3 \
      numpy==2.5.5 transformers==5.22.2 gliner==0.2.30 \
 && pip freeze > /versions.txt
RUN useradd --system --uid 10001 eval
USER 10001
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
