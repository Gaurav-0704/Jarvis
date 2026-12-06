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
# Long texts are scored in windows of words, so cost stays bounded.
WINDOW_WORDS = 256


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

    def detect(self, text: str) -> list[Span]:
        """Spans in ``text`` above the threshold, non-overlapping."""
        words = [(m.start(), m.end()) for m in WORD.finditer(text)]
        out: list[Span] = []
        for first in range(0, len(words), WINDOW_WORDS):
            window = words[first : first + WINDOW_WORDS]
            for st, ed, label, score in self._detect_words(
                [text[s:e] for s, e in window]
            ):
                out.append(Span(window[st][0], window[ed][1], label, score))
        return out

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
