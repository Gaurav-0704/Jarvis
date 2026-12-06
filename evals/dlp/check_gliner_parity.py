"""Check the torch-free GLiNER reimplementation against the official package
(#155): same spans on every eval text. Run in the eval container (it has the
``gliner`` package), no network:

    docker run --rm --network none -v <models>:/models:ro -v <repo>:/src:ro \
      -e PYTHONPATH=/src/services/redactor/src jarvis-redactor-eval \
      python /src/evals/dlp/check_gliner_parity.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from gliner import GLiNER
from jarvis_redactor.detector import LABELS, THRESHOLD
from jarvis_redactor.gliner_onnx import GlinerOnnx

MODEL = Path("/models/gliner-pii-edge")
HERE = Path(__file__).parent

ours = GlinerOnnx(MODEL, LABELS, THRESHOLD)
theirs = GLiNER.from_pretrained(
    str(MODEL),
    load_onnx_model=True,
    load_tokenizer=True,
    onnx_model_file="onnx/model_quint8.onnx",
    local_files_only=True,
)
texts = [
    c["text"]
    for name in ("cases.json", "cases_heldout.json")
    for c in json.loads((HERE / name).read_text())["cases"]
]
mismatches = 0
for text in texts:
    a = sorted((s.start, s.end, s.label) for s in ours.detect(text))
    b = sorted(
        (e["start"], e["end"], e["label"])
        for e in theirs.predict_entities(text, LABELS, threshold=THRESHOLD)
    )
    if a != b:
        mismatches += 1
        print(f"MISMATCH {text!r}\n  ours   {a}\n  theirs {b}")
print(f"{len(texts) - mismatches}/{len(texts)} texts give the same spans")
sys.exit(1 if mismatches else 0)
