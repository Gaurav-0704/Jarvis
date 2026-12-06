"""Long-text eval for the shipped redactor (#155, ADR 0033).

The model scores lower the deeper a secret sits in a long input, and the eval
cases are short. This plants every held-out secret case at several depths
(0, 250, 1,000 and 3,000 words) in ordinary filler and scores regex + the
shipped sidecar code (``jarvis_redactor``) for several window sizes. A size
passes when every depth is within SLACK cases of depth 0 (the short case).
It also reports latency per 1,000 words.

Run in the eval container with no network:

    docker run --rm --network none -v <models>:/models:ro -v <repo>:/src:ro \
      -e PYTHONPATH=/src/services/redactor/src:/src/packages/guardian/src \
      jarvis-redactor-eval python /src/evals/dlp/long_text_eval.py
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from jarvis_redactor import gliner_onnx as g
from jarvis_redactor.detector import LABELS, THRESHOLD, apply

from jarvis_guardian.dlp import redact

HERE = Path(__file__).parent
DEPTHS = (0, 250, 1000, 3000)
TRAILING_WORDS = 60
# (words per window, overlap) to compare; the first that passes is chosen.
SIZES = ((100, 30),)  # the shipped size; others can be passed as 120/30 ...
# A size passes when every depth is within one case of depth 0: the misses
# that remain are score dips on single cases, not a fall with depth
# (coordinator decision, 2026-12-06; ADR 0033 has the table).
SLACK = 1

# Ordinary sentences: names, dates, amounts and places in passing, no secrets.
FILLER = [
    "We met for coffee on Tuesday and talked about the plan for next quarter.",
    "Priya said the design review moved to Thursday at three.",
    "The invoice total was 240 euros, due at the end of the month.",
    "Can you book the meeting room for the team lunch next Friday?",
    "The train to Leeds was late again, so I joined the call from the platform.",
    "Thanks for the notes; I added two questions about the budget.",
    "Our flight lands at 18:40 and we will take a taxi to the hotel.",
    "Remember to water the plants and feed the cat while we are away.",
    "The quarterly report shows revenue up four percent on last year.",
    "Mum wants to know if we are coming for dinner on Sunday.",
    "I finished the first draft of the proposal and shared it with Tom.",
    "The school trip is on the 14th; the form needs a signature by Monday.",
]


def filler(words: int, seed: int) -> str:
    """About ``words`` words of ordinary text."""
    out: list[str] = []
    n = 0
    i = seed
    while n < words:
        sentence = FILLER[i % len(FILLER)]
        out.append(sentence)
        n += len(sentence.split())
        i += 7
    return " ".join(out)


def main() -> int:
    cases = [
        c
        for c in json.loads((HERE / "cases_heldout.json").read_text())["cases"]
        if c["secrets"]
    ]
    model = g.GlinerOnnx(Path("/models/gliner-pii-edge"), LABELS, THRESHOLD)
    total = sum(len(c["secrets"]) for c in cases)
    chosen = None
    sizes = (
        [tuple(int(x) for x in a.split("/")) for a in sys.argv[1:]]
        if len(sys.argv) > 1
        else list(SIZES)
    )
    for words, overlap in sizes:
        g.WINDOW_WORDS, g.OVERLAP_WORDS = words, overlap
        caught = dict.fromkeys(DEPTHS, 0)
        missed: dict[int, list[str]] = {d: [] for d in DEPTHS}
        n_words = 0
        seconds = 0.0
        for k, case in enumerate(cases):
            for depth in DEPTHS:
                before = filler(depth, k) if depth else ""
                text = f"{before} {case['text']} {filler(TRAILING_WORDS, k + 3)}"
                text = text.strip()
                start = time.perf_counter()
                first = redact(text).text
                out, _ = apply(first, model.detect(first))
                seconds += time.perf_counter() - start
                n_words += len(text.split())
                caught[depth] += sum(s not in out for s in case["secrets"])
                if any(s in out for s in case["secrets"]):
                    missed[depth].append(case["id"])
        per_k = 1000 * seconds / n_words
        ok = all(caught[d] >= caught[0] - SLACK for d in DEPTHS)
        row = ", ".join(f"depth {d}: {caught[d]}/{total}" for d in DEPTHS)
        print(
            f"window {words} overlap {overlap}: {row}; "
            f"{per_k * 1000:.0f} ms per 1,000 words; "
            f"{'PASS' if ok else 'fail'}",
            flush=True,
        )
        for d in DEPTHS:
            print(f"  missed at depth {d}: {', '.join(missed[d]) or '-'}", flush=True)
        if ok and chosen is None:
            chosen = (words, overlap)
    print(f"chosen: {chosen}")
    return 0 if chosen else 1


if __name__ == "__main__":
    sys.exit(main())
