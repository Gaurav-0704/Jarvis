"""Score candidate local redaction models on the DLP eval (#155, D3).

Run inside the eval container with no network (infra/redactor/eval.Dockerfile):

    docker run --rm --network none -v <models>:/models:ro -v <repo>:/src:ro \
        jarvis-redactor-eval python /src/evals/dlp/model_eval.py

For each model it reports, on the tuning and the held-out set:
- the model alone;
- the model as the second layer after the regex filter (how it would run);
- latency per case (median, p95) and peak memory of the process.

Only the labels that matter here are kept: secrets, account numbers and
addresses. Person, date, email, phone and URL labels are dropped: the app
needs names and dates, and the regex filter handles the rest.
"""

from __future__ import annotations

import json
import os
import resource
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import dlp_eval  # noqa: E402

MODELS = Path("/models")
Span = tuple[int, int, str]


def _apply(text: str, spans: list[Span]) -> str:
    out, pos = [], 0
    for start, end, label in sorted(spans):
        if start < pos:
            continue
        out.append(text[pos:start])
        out.append(f"[REDACTED:MODEL_{label.upper()}]")
        pos = end
    out.append(text[pos:])
    return "".join(out)


# --- openai/privacy-filter (ONNX q4, onnxruntime + tokenizers) -----------------

PF_KEEP = {"secret", "account_number", "private_address"}


def privacy_filter() -> Callable[[str], list[Span]]:
    import numpy as np  # noqa: PLC0415
    import onnxruntime as ort  # noqa: PLC0415
    from tokenizers import Tokenizer  # noqa: PLC0415

    root = MODELS / "privacy-filter"
    config = json.loads((root / "config.json").read_text())
    id2label = {int(k): v for k, v in config["id2label"].items()}
    tok = Tokenizer.from_file(str(root / "tokenizer.json"))
    sess = ort.InferenceSession(
        str(root / "onnx" / "model_q4.onnx"), providers=["CPUExecutionProvider"]
    )
    names = [i.name for i in sess.get_inputs()]

    def run(text: str) -> list[Span]:
        enc = tok.encode(text, add_special_tokens=False)
        ids = np.array([enc.ids], dtype=np.int64)
        feed = {"input_ids": ids}
        if "attention_mask" in names:
            feed["attention_mask"] = np.ones_like(ids)
        logits = sess.run(None, feed)[0][0]
        labels = [id2label[int(i)] for i in logits.argmax(-1)]
        spans: list[Span] = []
        cur: list[int] | None = None
        cur_label = ""
        for (start, end), tag in zip(enc.offsets, labels, strict=True):
            if tag == "O":
                if cur:
                    spans.append((cur[0], cur[1], cur_label))
                cur = None
                continue
            boundary, _, label = tag.partition("-")
            if cur is None or boundary in ("B", "S") or label != cur_label:
                if cur:
                    spans.append((cur[0], cur[1], cur_label))
                cur, cur_label = [start, end], label
            else:
                cur[1] = end
            if boundary in ("E", "S"):
                spans.append((cur[0], cur[1], cur_label))
                cur = None
        if cur:
            spans.append((cur[0], cur[1], cur_label))
        # Token offsets can include a leading space; trim it.
        out = []
        for s, e, label in spans:
            while s < e and text[s].isspace():
                s += 1
            if label in PF_KEEP and s < e:
                out.append((s, e, label))
        return out

    return run


# --- knowledgator/gliner-pii-edge-v1.0 (ONNX uint8, gliner package) -------------

GLINER_THRESHOLD = float(os.environ.get("GLINER_THRESHOLD", "0.5"))
GLINER_LABELS = [
    "password",
    "pin",
    "one-time code",
    "bank account number",
    "routing number",
    "credit card number",
    "cvv",
    "social security number",
    "passport number",
    "driver license number",
    "national id number",
    "street address",
]


def gliner() -> Callable[[str], list[Span]]:
    from gliner import GLiNER  # noqa: PLC0415

    model = GLiNER.from_pretrained(
        str(MODELS / "gliner-pii-edge"),
        load_onnx_model=True,
        load_tokenizer=True,
        onnx_model_file="onnx/model_quint8.onnx",
        local_files_only=True,
    )

    def run(text: str) -> list[Span]:
        ents = model.predict_entities(text, GLINER_LABELS, threshold=GLINER_THRESHOLD)
        return [(e["start"], e["end"], e["label"].replace(" ", "_")) for e in ents]

    return run


def evaluate(name: str, detect: Callable[[str], list[Span]]) -> None:
    regex = dlp_eval.baseline()
    for title, path in (
        ("tuning", dlp_eval.CASES_FILE),
        ("held-out", dlp_eval.HELDOUT_FILE),
    ):
        cases = dlp_eval.load(path)
        times: list[float] = []

        def alone(text: str) -> str:
            t0 = time.perf_counter()
            spans = detect(text)
            times.append(time.perf_counter() - t0)
            return _apply(text, spans)

        def layered(text: str) -> str:
            first = regex(text)
            return _apply(first, detect(first))

        print(f"\n== {name}, {title}: model alone")
        print(dlp_eval.report(dlp_eval.score(alone, cases)))
        print(f"== {name}, {title}: regex then model")
        print(dlp_eval.report(dlp_eval.score(layered, cases)))
        ms = sorted(t * 1000 for t in times)
        p95 = ms[int(0.95 * (len(ms) - 1))]
        print(f"latency per case: median {statistics.median(ms):.0f} ms, p95 {p95:.0f} ms")
    peak_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"peak memory so far: {peak_mb:.0f} MB")


if __name__ == "__main__":
    which = sys.argv[1:] or ["privacy-filter", "gliner"]
    print("== regex alone (for reference)")
    for title, path in (("tuning", dlp_eval.CASES_FILE), ("held-out", dlp_eval.HELDOUT_FILE)):
        print(f"-- {title}")
        print(dlp_eval.report(dlp_eval.score(dlp_eval.baseline(), dlp_eval.load(path))))
    loaders = {"privacy-filter": privacy_filter, "gliner": gliner}
    for name in which:
        t0 = time.perf_counter()
        detect = loaders[name]()
        print(f"\n{name}: loaded in {time.perf_counter() - t0:.1f} s")
        evaluate(name, detect)
