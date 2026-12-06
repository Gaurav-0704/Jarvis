"""GLiNER token-level inference on onnxruntime, without torch (#155, ADR 0033).

A faithful reimplementation of the ``gliner`` package's preprocessing and
token-level decoding for ``knowledgator/gliner-pii-edge-v1.0``, so the
sidecar needs only onnxruntime, tokenizers and numpy (all hash-pinned from
PyPI). ``evals/dlp/check_gliner_parity.py`` checks it gives the same spans
as the official package on every eval text.

1. Words: ``\\w+(?:[-_]\\w+)*|\\S`` (the package's whitespace splitter).
2. Prompt: ``<<ENT>> label <<ENT>> label ... <<SEP>>`` before the words, all
   tokenized as pre-split words; the first sub-token of each text word maps
   to that word (1-based) in ``words_mask``.
3. Scores: sigmoid of the start, end and inside logits per word and label.
   A span runs from a start above the threshold to an end of the same
   label at or after it, with every inside score above the threshold; its
   score is the smallest of those. Overlapping spans are resolved greedily,
   best score first (flat).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

WORD = re.compile(r"\w+(?:[-_]\w+)*|\S")
# Long texts are scored in windows, so cost and memory stay bounded: at most
# WINDOW_WORDS words and WINDOW_TOKENS sub-tokens (the encoder takes about
# 8,000; GLiNER's own max_len is 2,048 words). Windows overlap by
# OVERLAP_WORDS, so a keyword at the end of one window and its value at the
# start of the next are still seen together. A word longer than
# MAX_WORD_CHARS (a hex blob, a long id, a run of Chinese or Japanese with no
# spaces) is split into pieces of that length, so the model sees all of it
# and a span covers only the pieces it found. The model's scores fall the deeper a
# secret sits in a long window, so windows are short: 100 words with 30 of
# overlap, chosen on evals/dlp/long_text_eval.py (ADR 0033).
WINDOW_WORDS = 100
WINDOW_TOKENS = 1024
OVERLAP_WORDS = 30
MAX_WORD_CHARS = 64


def split_words(text: str) -> list[tuple[int, int]]:
    """Word offsets in ``text`` (the package's splitter), with words longer
    than MAX_WORD_CHARS cut into pieces of at most that length."""
    out: list[tuple[int, int]] = []
    for m in WORD.finditer(text):
        for start in range(m.start(), m.end(), MAX_WORD_CHARS):
            out.append((start, min(start + MAX_WORD_CHARS, m.end())))
    return out


def windows(token_counts: list[int], budget: int) -> list[tuple[int, int]]:
    """``[first, last)`` word ranges: at most WINDOW_WORDS words and
    ``budget`` tokens each, overlapping by up to OVERLAP_WORDS words."""
    out: list[tuple[int, int]] = []
    first = 0
    n = len(token_counts)
    while first < n:
        last, used = first, 0
        while (
            last < n
            and last - first < WINDOW_WORDS
            and (last == first or used + token_counts[last] <= budget)
        ):
            used += token_counts[last]
            last += 1
        out.append((first, last))
        if last >= n:
            break
        # At most half a window of overlap, so short windows (long words)
        # still move on quickly.
        first = max(first + 1, last - min(OVERLAP_WORDS, (last - first) // 2))
    return out


@dataclass(frozen=True)
class Span:
    """A detected span in the text: character offsets and its label."""

    start: int
    end: int
    label: str
    score: float


class GlinerOnnx:
    """A loaded GLiNER token-level ONNX model with fixed labels."""

    def __init__(
        self,
        model_dir: Path,
        labels: list[str],
        threshold: float,
        onnx_file: str = "onnx/model_quint8.onnx",
    ) -> None:
        config = json.loads((model_dir / "gliner_config.json").read_text())
        if config.get("span_mode") != "token_level":
            msg = "only token-level GLiNER models are supported"
            raise ValueError(msg)
        self._ent = str(config["ent_token"])
        self._sep = str(config["sep_token"])
        self._tok = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self._sess = ort.InferenceSession(
            str(model_dir / onnx_file),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        self.labels = list(labels)
        self.threshold = threshold
        self._prompt: list[str] = []
        for label in self.labels:
            self._prompt += [self._ent, label]
        self._prompt.append(self._sep)
        # The prompt's sub-tokens plus the start and end tokens.
        self._prompt_tokens = len(
            self._tok.encode(self._prompt, is_pretokenized=True).ids
        )

    def detect(self, text: str) -> list[Span]:
        """Spans in ``text`` above the threshold, non-overlapping."""
        words = split_words(text)
        if not words:
            return []
        shown = [text[s:e] for s, e in words]
        counts = [
            max(1, len(e.ids))
            for e in self._tok.encode_batch(
                [[w] for w in shown], is_pretokenized=True, add_special_tokens=False
            )
        ]
        found: list[Span] = []
        for first, last in windows(counts, WINDOW_TOKENS - self._prompt_tokens):
            for st, ed, label, score in self._detect_words(shown[first:last]):
                found.append(
                    Span(words[first + st][0], words[first + ed][1], label, score)
                )
        return _union(found)

    def _detect_words(self, words: list[str]) -> list[tuple[int, int, str, float]]:
        if not words:
            return []
        enc = self._tok.encode(self._prompt + words, is_pretokenized=True)
        prompt_len = len(self._prompt)
        mask: list[int] = []
        previous: int | None = None
        for wid in enc.word_ids:
            if wid is None or wid < prompt_len or wid == previous:
                mask.append(0)
            else:
                mask.append(wid - prompt_len + 1)
            previous = wid
        ids = np.array([enc.ids], dtype=np.int64)
        feed = {
            "input_ids": ids,
            "attention_mask": np.ones_like(ids),
            "words_mask": np.array([mask], dtype=np.int64),
            "text_lengths": np.array([[len(words)]], dtype=np.int64),
        }
        logits: Any = self._sess.run(None, feed)[0]
        # (batch, words, labels, [start, end, inside])
        probs = 1.0 / (
            1.0 + np.exp(-np.asarray(logits[0, : len(words)], dtype=np.float64))
        )
        return _decode(probs, self.labels, self.threshold)


def _union(spans: list[Span]) -> list[Span]:
    """Spans from overlapping windows, merged: overlapping hits become one
    span covering all of them (the label of the best score), so nothing one
    window found is dropped."""
    merged: list[Span] = []
    for span in sorted(spans, key=lambda s: (s.start, s.end)):
        if merged and span.start < merged[-1].end:
            last = merged[-1]
            best = last if last.score >= span.score else span
            merged[-1] = Span(
                last.start, max(last.end, span.end), best.label, best.score
            )
        else:
            merged.append(span)
    return merged


def _decode(
    probs: Any, labels: list[str], threshold: float
) -> list[tuple[int, int, str, float]]:
    start, end, inside = probs[..., 0], probs[..., 1], probs[..., 2]
    candidates: list[tuple[int, int, str, float]] = []
    starts = list(zip(*np.where(start > threshold), strict=True))
    ends = list(zip(*np.where(end > threshold), strict=True))
    for st, c_st in starts:
        for ed, c_ed in ends:
            if ed < st or c_st != c_ed:
                continue
            ins = inside[st : ed + 1, c_st]
            if bool((ins < threshold).any()):
                continue
            score = float(min(ins.min(), start[st, c_st], end[ed, c_ed]))
            candidates.append((int(st), int(ed), labels[int(c_st)], score))
    chosen: list[tuple[int, int, str, float]] = []
    for span in sorted(candidates, key=lambda s: -s[3]):
        if all(span[0] > c[1] or c[0] > span[1] for c in chosen):
            chosen.append(span)
    return sorted(chosen)
