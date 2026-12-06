"""Token-level GLiNER decoding without the model (#155): synthetic scores."""

from __future__ import annotations

import numpy as np
from jarvis_redactor.gliner_onnx import WORD, _decode

LABELS = ["password", "street address"]


def _probs(words: int) -> np.ndarray:
    return np.full((words, len(LABELS), 3), 0.01)


def test_a_span_needs_start_end_and_every_inside_above_the_threshold() -> None:
    p = _probs(5)
    p[1, 1] = [0.9, 0.1, 0.9]  # start of "street address" at word 1
    p[2, 1] = [0.1, 0.1, 0.9]
    p[3, 1] = [0.1, 0.95, 0.8]  # end at word 3
    assert _decode(p, LABELS, 0.7) == [(1, 3, "street address", 0.8)]
    p[2, 1, 2] = 0.5  # a weak inside word breaks the span
    assert _decode(p, LABELS, 0.7) == []


def test_start_and_end_must_be_the_same_label() -> None:
    p = _probs(3)
    p[0, 0] = [0.9, 0.1, 0.9]
    p[1, 1] = [0.1, 0.9, 0.9]
    assert _decode(p, LABELS, 0.7) == []


def test_overlaps_keep_the_best_span() -> None:
    p = _probs(3)
    p[0, 0] = [0.95, 0.95, 0.95]  # "password" on word 0 alone
    p[0, 1] = [0.8, 0.1, 0.8]  # "street address" words 0-1
    p[1, 1] = [0.1, 0.8, 0.8]
    assert _decode(p, LABELS, 0.7) == [(0, 0, "password", 0.95)]


def test_words_split_like_the_package() -> None:
    words = [m.group() for m in WORD.finditer("pw: hunter-2_x, ok!")]
    assert words == ["pw", ":", "hunter-2_x", ",", "ok", "!"]
