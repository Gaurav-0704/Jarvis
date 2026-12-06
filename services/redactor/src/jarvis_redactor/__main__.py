"""Start the redactor sidecar (#155, ADR 0033).

    python -m jarvis_redactor

Reads ``REDACTOR_MODEL_DIR`` (default ``/model``, mounted read-only) and the
token from the file named by ``REDACTOR_TOKEN_FILE`` (a Docker secret, at
least 32 characters). Refuses to start if a model file's SHA-256 differs
from the pinned value, so a swapped model never loads.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
from pathlib import Path

# The files the sidecar loads, pinned (knowledgator/gliner-pii-edge-v1.0 at
# 9b7f39b0a2da971a5beea78d35f1539d4009c891; infra/redactor/models.sha256).
PINNED = {
    "onnx/model_quint8.onnx": (
        "988acb03456b26e2d9f2521016d820310c2ed64deb4a846297d3289f0c2eb7e4"
    ),
    "tokenizer.json": (
        "84b3a9b18f04a0ccd03b72d9f871b7e0bec40fd7021ef50bc30a7c3693c11205"
    ),
    "gliner_config.json": (
        "77e6b57335c4bfd461e9041682196dd6c373a0b09bbd9269ef9e95b807915340"
    ),
}


def verify(model_dir: Path, pinned: dict[str, str] = PINNED) -> None:
    """Raise unless every pinned file exists and matches its SHA-256."""
    for name, expected in pinned.items():
        path = model_dir / name
        if not path.is_file():
            msg = f"model file missing: {name} (run infra/redactor/fetch-model.sh)"
            raise SystemExit(msg)
        digest = hashlib.sha256()
        with path.open("rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                digest.update(block)
        if digest.hexdigest() != expected:
            msg = f"model file does not match its pinned SHA-256: {name}"
            raise SystemExit(msg)


def read_token(path: str) -> str:
    """The shared token from its secret file (one trailing newline removed)."""
    text = Path(path).read_text(encoding="utf-8")
    return text.removesuffix("\n").removesuffix("\r")


def main() -> None:
    """Verify the model, load it, serve."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    model_dir = Path(os.environ.get("REDACTOR_MODEL_DIR", "/model"))
    token_file = os.environ.get("REDACTOR_TOKEN_FILE")
    if not token_file:
        raise SystemExit("REDACTOR_TOKEN_FILE is not set")
    verify(model_dir)
    from jarvis_redactor.detector import LABELS, THRESHOLD
    from jarvis_redactor.gliner_onnx import GlinerOnnx
    from jarvis_redactor.server import serve

    model = GlinerOnnx(model_dir, LABELS, THRESHOLD)
    server = serve("0.0.0.0", 8080, read_token(token_file), model.detect)  # noqa: S104
    logging.getLogger("jarvis_redactor").info("redactor ready")
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    sys.exit(main())
