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


def verify(model_dir: Path, pinned: dict[str, str]) -> None:
    """Raise unless every pinned file exists and matches its SHA-256."""
    for name, expected in pinned.items():
        path = model_dir / name
        if not path.is_file():
            msg = f"model file missing: {name} (run infra/embedder/fetch-models.sh)"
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
    name = os.environ.get("EMBEDDER_MODEL", DEFAULT)
    if name not in MODELS:
        raise SystemExit(f"EMBEDDER_MODEL must be one of {sorted(MODELS)}")
    spec = MODELS[name]
    model_dir = Path(os.environ.get("EMBEDDER_MODEL_DIR", "/models")) / spec.folder
    token_file = os.environ.get("EMBEDDER_TOKEN_FILE")
    if not token_file:
        raise SystemExit("EMBEDDER_TOKEN_FILE is not set")
    verify(model_dir, spec.pinned)
    from jarvis_embedder.onnx_model import OnnxEmbedder
    from jarvis_embedder.server import serve

    model = OnnxEmbedder(model_dir, spec)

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
