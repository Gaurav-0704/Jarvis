"""Sentence embeddings on onnxruntime, without torch (Phase 13.1b, ADR 0046).

The sentence-transformers recipe both candidate models were trained with:
tokenize (truncated to the model's length, padded to the longest text in
the batch), run the encoder, average the token vectors where the attention
mask is 1 (mean pooling), and scale each result to unit length. The sidecar
needs only onnxruntime, tokenizers and numpy, all hash-pinned from PyPI.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

import numpy as np
import onnxruntime as ort
from numpy.typing import NDArray
from tokenizers import Tokenizer

from jarvis_embedder.models import Spec

Matrix = NDArray[np.float32]
# Texts run through the encoder at once. Bounds memory: the encoder's
# activations grow with batch x tokens^2.
BATCH = 16


class OnnxEmbedder:
    """One model, loaded once. :meth:`embed` is safe to call from several
    threads (onnxruntime sessions are)."""

    def __init__(
        self, files: Mapping[str, bytes], spec: Spec, threads: int = 2
    ) -> None:
        """``files``: the model's pinned files, by name, as the bytes whose
        SHA-256 was checked (``__main__.verify``). Nothing is read from disk
        here, so a file swapped after the check is never loaded."""
        pooling = json.loads(files["1_Pooling/config.json"].decode("utf-8"))
        if not pooling.get("pooling_mode_mean_tokens") or (
            pooling.get("word_embedding_dimension") != spec.dims
        ):
            msg = f"{spec.name}: expected mean pooling at {spec.dims} dimensions"
            raise ValueError(msg)
        self.spec = spec
        self.model = spec.model_id
        self.dims = spec.dims
        self._tokenizer = Tokenizer.from_str(files["tokenizer.json"].decode("utf-8"))
        self._tokenizer.enable_truncation(max_length=spec.max_tokens)
        pad = self._tokenizer.token_to_id("<pad>")
        self._tokenizer.enable_padding(pad_id=pad or 0, pad_token="<pad>")  # noqa: S106
        # No usage telemetry. The container has no route out anyway, but it
        # should not even try.
        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            files[spec.onnx], options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._session.get_inputs()}

    def embed(self, texts: Sequence[str], *, query: bool = False) -> Matrix:
        """One unit-length float32 vector per text, in order."""
        prefix = self.spec.query_prefix if query else self.spec.passage_prefix
        out = np.zeros((len(texts), self.dims), dtype=np.float32)
        for first in range(0, len(texts), BATCH):
            chunk = [prefix + t for t in texts[first : first + BATCH]]
            out[first : first + len(chunk)] = self._run(chunk)
        return out

    def _run(self, texts: list[str]) -> Matrix:
        encoded = self._tokenizer.encode_batch(texts)
        ids = np.array([e.ids for e in encoded], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self._inputs:
            feed["token_type_ids"] = np.zeros_like(ids)
        hidden = np.asarray(self._session.run(None, feed)[0], dtype=np.float32)
        return pool(hidden, mask)


def pool(hidden: NDArray[np.float32], mask: NDArray[np.int64]) -> Matrix:
    """Mean of the token vectors where ``mask`` is 1, scaled to unit length
    (a text with no tokens gives a zero vector)."""
    weights = mask[:, :, None].astype(np.float32)
    summed = (hidden * weights).sum(axis=1)
    counts = np.maximum(weights.sum(axis=1), 1.0)
    mean = summed / counts
    norms = np.linalg.norm(mean, axis=1, keepdims=True)
    return (mean / np.maximum(norms, 1e-12)).astype(np.float32)
