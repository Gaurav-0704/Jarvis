"""Token-level GLiNER decoding without the model (#155): synthetic scores."""

from __future__ import annotations

import itertools

import numpy as np
from jarvis_redactor.gliner_onnx import (
    MAX_WORD_CHARS,
    OVERLAP_WORDS,
    WINDOW_WORDS,
    WORD,
    Span,
    _decode,
    _union,
    split_words,
    windows,
)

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


def test_windows_cover_every_word_and_overlap() -> None:
    counts = [1] * 600
    ws = windows(counts, 10_000)
    assert ws[0] == (0, WINDOW_WORDS)
    assert ws[-1][1] == 600
    for (_, a_end), (b_start, _) in itertools.pairwise(ws):
        assert a_end - b_start == OVERLAP_WORDS  # keyword and value seen together
    covered = set().union(*(range(a, b) for a, b in ws))
    assert covered == set(range(600))


def test_windows_respect_the_token_budget() -> None:
    """Review: one long word or many sub-tokens can't blow the window up."""
    counts = [5] * 100 + [400] + [5] * 100
    ws = windows(counts, 500)
    for a, b in ws:
        assert sum(counts[a:b]) <= 500 or b - a == 1
    assert ws[-1][1] == len(counts)
    # A single word over the budget still gets its own window (no loop).
    assert windows([900], 500) == [(0, 1)]


def test_hits_from_overlapping_windows_are_unioned() -> None:
    """Nothing one window found is dropped: overlaps merge into one span."""
    spans = [
        Span(0, 5, "password", 0.8),
        Span(3, 9, "street address", 0.9),
        Span(20, 25, "pin", 0.75),
        Span(20, 25, "pin", 0.75),  # the same hit from two windows
    ]
    assert _union(spans) == [
        Span(0, 9, "street address", 0.9),
        Span(20, 25, "pin", 0.75),
    ]


def test_long_words_are_split_into_pieces_not_cut() -> None:
    """Review: a 2,000-character run of Chinese is one "word"; cut to 64
    characters, the model never saw the rest."""
    text = "pw " + "密" * 150 + " ok"
    words = split_words(text)
    assert words[0] == (0, 2)
    pieces = words[1:-1]
    assert [e - s for s, e in pieces] == [MAX_WORD_CHARS, MAX_WORD_CHARS, 22]
    assert pieces[0][0] == 3 and pieces[-1][1] == 153  # every character covered
    assert words[-1] == (154, 156)


def test_words_split_like_the_package() -> None:
    words = [m.group() for m in WORD.finditer("pw: hunter-2_x, ok!")]
    assert words == ["pw", ":", "hunter-2_x", ",", "ok", "!"]
