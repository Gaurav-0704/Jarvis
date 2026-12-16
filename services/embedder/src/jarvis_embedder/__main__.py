"""Start the embedding sidecar (Phase 13.1b, ADR 0046).

    python -m jarvis_embedder

Reads ``EMBEDDER_MODEL`` (a name from :data:`jarvis_embedder.models.MODELS`,
default the D4 eval's choice), ``EMBEDDER_MODEL_DIR`` (default ``/models``,
mounted read-only; the model is in its own folder below it) and the token
from the file named by ``EMBEDDER_TOKEN_FILE`` (a Docker secret, at least 32
characters). Refuses to start if a model file's SHA-256 differs from the
pinned value, so a swapped model never loads.
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from jarvis_embedder.models import DEFAULT, MODELS


def verify(model_dir: Path, pinned: dict[str, str]) -> dict[str, bytes]:
    """Every pinned file's bytes, read once and checked against its SHA-256;
    exit if one is missing or differs. The model is loaded from these bytes,
    never by reopening the files, so a file can't be swapped in between."""
    files: dict[str, bytes] = {}
    for name, expected in pinned.items():
        path = model_dir / name
        if not path.is_file():
            msg = f"model file missing: {name} (run infra/embedder/fetch-models.sh)"
            raise SystemExit(msg)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            msg = f"model file does not match its pinned SHA-256: {name}"
            raise SystemExit(msg)
        files[name] = data
    return files


def read_token(path: str) -> str:
    """The shared token from its secret file, read exactly as the core reads
    it (``jarvis_core.secret_files``) and as the health check does: one
    trailing newline (``\\n`` or ``\\r\\n``) removed, nothing else."""
    text = Path(path).read_bytes().decode("utf-8")  # no newline translation
    if text.endswith("\r\n"):
        return text[:-2]
    return text.removesuffix("\n")


def main() -> None:
    """Verify the model, load it, serve."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    name = os.environ.get("EMBEDDER_MODEL", DEFAULT)
    if name not in MODELS:
        raise SystemExit(f"EMBEDDER_MODEL must be one of {sorted(MODELS)}")
    spec = MODELS[name]
    model_dir = Path(os.environ.get("EMBEDDER_MODEL_DIR", "/models")) / spec.folder
    token_file = os.environ.get("EMBEDDER_TOKEN_FILE")
    if not token_file:
        raise SystemExit("EMBEDDER_TOKEN_FILE is not set")
    files = verify(model_dir, spec.pinned)
    from jarvis_embedder.onnx_model import OnnxEmbedder
    from jarvis_embedder.server import serve

    model = OnnxEmbedder(files, spec)
    del files  # onnxruntime and the tokenizer keep their own copies

    def embed(texts: Sequence[str], query: bool) -> NDArray[np.float32]:
        return model.embed(texts, query=query)

    server = serve(
        "0.0.0.0",  # noqa: S104 - internal network only, no published port
        8080,
        read_token(token_file),
        embed,
        model.model,
        model.dims,
    )
    logging.getLogger("jarvis_embedder").info("embedder ready")
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
