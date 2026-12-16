"""D4: choose the local embedding model (Phase 13.1b, ADR 0046, #656).

Runs each candidate the embedding sidecar ships (``jarvis_embedder.models``)
through the sidecar's own code (``OnnxEmbedder``), on the laptop's CPU, with
no network and no model API. Three parts:

1. **jarvis-memory-v1 retrieval.** For every question, the model embeds the
   question and the owner's past messages and returns the 10 nearest. Scored
   like the keyword baseline: recall@10 per category, with the trap turns,
   and the fact questions split by language. Scored twice: vectors alone,
   and fused with the keyword ranking (reciprocal rank fusion), the way
   recall will use them (slice 13.3 tunes the real blend).
2. **Cross-lingual probe.** The set's ten remembered facts are written in
   all five forms the owner uses (``generate.py``'s ``SAY``: English, Hindi,
   Hinglish, Telugu, romanised Telugu). For every fact said in one form, the
   same fact must be the nearest of the ten in each other form: a fact told
   in Telugu and asked about in English (or Hinglish) must be found. The ten
   include near-duplicates (two meeting preferences, two channels, a sibling
   and a sibling who moved), so it is not only about shared names.
3. **Cost.** Texts embedded per second on one batch and the process's
   memory growth from loading the model.

Run in the dev container, with the models fetched (``infra/embedder/
fetch-models.sh e5-small`` and ``minilm-l12``)::

    python evals/quality/memory/model_eval.py --models ~/.jarvis/models/embedder \
        --only multilingual-e5-small
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray

from jarvis_core import memory_eval as m

Matrix = NDArray[np.float32]
K = 10
LANGS = ("en", "hi", "hinglish", "te", "te_rom")
# Values for the fact templates, the same in every language (glossed where
# the generator glosses them).
VALUES = {
    "city": "Jaipur",
    "city2": "Delhi",
    "city3": "Mumbai",
    "sib": "Anjali",
    "rel": "sister",
    "time": "4 pm",
    "m1": "morning",
    "m2": "evening",
    "diet": "vegetarian",
    "chan1": "email",
    "chan2": "WhatsApp",
    "remind_task": "ask about the December script",
    "remind_person": "Pooja",
}


class Embedder(Protocol):
    model: str

    def embed(self, texts: Sequence[str], *, query: bool = False) -> Matrix: ...


def _generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location("jarvis_memory_v1_gen", m.GENERATOR)
    if spec is None or spec.loader is None:  # pragma: no cover - the file is ours
        msg = f"can't load {m.GENERATOR}"
        raise RuntimeError(msg)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# --- 1. retrieval on jarvis-memory-v1 -----------------------------------------------


class VectorRetriever:
    """The ``K`` past owner messages nearest the question (cosine), never
    abstaining. Message vectors are computed once per owner."""

    def __init__(self, embedder: Embedder) -> None:
        self.embedder = embedder
        self._turns: dict[str, tuple[list[tuple[str, str]], Matrix]] = {}

    def _owner(self, history: m.History) -> tuple[list[tuple[str, str]], Matrix]:
        if history.owner_id not in self._turns:
            turns = [
                (s.date, t.id, t.text)
                for s in history.sessions
                for t in s.turns
                if t.role == "user"
            ]
            matrix = self.embedder.embed([text for _, _, text in turns])
            self._turns[history.owner_id] = (
                [(date, tid) for date, tid, _ in turns],
                matrix,
            )
        return self._turns[history.owner_id]

    def retrieve(self, history: m.History, query: m.Query, k: int) -> m.Retrieval:
        """Top ``k`` earlier owner turns by cosine similarity."""
        ids, matrix = self._owner(history)
        q = self.embedder.embed([query.text], query=True)[0]
        scores = matrix @ q
        before = np.array([date < query.asked_on for date, _ in ids])
        scores = np.where(before, scores, -np.inf)
        top = np.argsort(-scores)[:k]
        return m.Retrieval(tuple(ids[i][1] for i in top if np.isfinite(scores[i])))


class FusedRetriever:
    """Vectors and keywords together, as recall will use them (slice 13.3):
    reciprocal rank fusion of the two rankings (each turn scores
    ``1 / (RRF_K + rank)`` in each list it appears in). Abstains only when
    both lists are empty."""

    RRF_K = 60
    DEPTH = 50

    def __init__(self, vector: VectorRetriever) -> None:
        self.vector = vector
        self.keyword = m.KeywordBaseline()

    def retrieve(self, history: m.History, query: m.Query, k: int) -> m.Retrieval:
        """Top ``k`` turns by fused rank."""
        lists = (
            self.vector.retrieve(history, query, self.DEPTH).turns,
            self.keyword.retrieve(history, query, self.DEPTH).turns,
        )
        score: dict[str, float] = defaultdict(float)
        for turns in lists:
            for rank, turn in enumerate(turns):
                score[turn] += 1.0 / (self.RRF_K + rank + 1)
        best = sorted(score, key=lambda t: score[t], reverse=True)[:k]
        return m.Retrieval(tuple(best), abstain=not best)


@dataclass(frozen=True)
class RetrievalResult:
    scores: dict[str, m.CategoryScore]
    by_lang: dict[str, tuple[int, int]]  # fact questions: (hits, questions)


def score_retrieval(data: m.MemorySet, system: m.Retriever) -> RetrievalResult:
    """Recall@K per category, and the fact questions' hits per language."""
    by_lang: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for o in data.owners:
        history = o.history
        for q in o.questions:
            if q.category not in m.FACT_CATEGORIES:
                continue
            hit, _ = m.judge(q, system.retrieve(history, q.query, K), K)
            by_lang[q.lang][0] += int(hit)
            by_lang[q.lang][1] += 1
    return RetrievalResult(
        m.score_retrieval(data, system, K),
        {lang: (h, n) for lang, (h, n) in sorted(by_lang.items())},
    )


# --- 2. the cross-lingual probe -----------------------------------------------------


def probe_sentences(gen: ModuleType | None = None) -> dict[str, dict[str, str]]:
    """``{language: {fact: sentence}}``: every fact in every form."""
    gen = gen or _generator()
    say: dict[str, dict[str, str]] = gen.SAY
    gloss: dict[str, dict[str, str]] = gen.GLOSS
    out: dict[str, dict[str, str]] = {lang: {} for lang in LANGS}
    for fact, forms in say.items():
        for lang in LANGS:
            local = {k: gloss.get(lang, {}).get(v, v) for k, v in VALUES.items()}
            out[lang][fact] = forms[lang].format(**local)
    return out


def score_probe(embedder: Embedder, sentences: dict[str, dict[str, str]]) -> Matrix:
    """``[a, b]``: the share of facts said in form ``a`` whose nearest of the
    ten in form ``b`` is the same fact (the diagonal compares a form with
    itself, so it is 1 for any model and left out of averages)."""
    facts = sorted(sentences["en"])
    vecs = {lang: embedder.embed([sentences[lang][f] for f in facts]) for lang in LANGS}
    out = np.zeros((len(LANGS), len(LANGS)), dtype=np.float32)
    for a, la in enumerate(LANGS):
        for b, lb in enumerate(LANGS):
            nearest = np.argmax(vecs[la] @ vecs[lb].T, axis=1)
            out[a, b] = float(np.mean(nearest == np.arange(len(facts))))
    return out


def off_diagonal_mean(matrix: Matrix) -> float:
    """The mean of the cross-form cells."""
    mask = ~np.eye(len(matrix), dtype=bool)
    return float(matrix[mask].mean())


# --- 3. cost -----------------------------------------------------------------------


def rss_mb() -> float:
    """This process's resident memory (Linux), in MB; 0 elsewhere."""
    try:
        status = Path("/proc/self/status").read_text(encoding="utf-8")
    except OSError:
        return 0.0
    found = re.search(r"^VmRSS:\s+(\d+) kB", status, re.M)
    return int(found.group(1)) / 1024 if found else 0.0


def texts_per_second(embedder: Embedder, texts: Sequence[str]) -> float:
    """Passages embedded per second (one warm-up call first)."""
    embedder.embed(texts[:4])
    start = time.perf_counter()
    embedder.embed(texts)
    return len(texts) / (time.perf_counter() - start)


# --- the run -----------------------------------------------------------------------


def evaluate(
    name: str,
    load: Callable[[], Embedder],
    data: m.MemorySet,
    sentences: dict[str, dict[str, str]],
) -> dict[str, Any]:
    """Every part for one model, as plain data."""
    before = rss_mb()
    embedder = load()
    loaded = rss_mb()
    sample = [
        t.text
        for s in data.owners[0].sessions[:60]
        for t in s.turns
        if t.role == "user"
    ][:256]
    speed = texts_per_second(embedder, sample)
    start = time.perf_counter()
    vector = VectorRetriever(embedder)
    retrieval = score_retrieval(data, vector)
    seconds = time.perf_counter() - start
    fused = score_retrieval(data, FusedRetriever(vector))
    probe = score_probe(embedder, sentences)
    return {
        "model": name,
        "model_id": embedder.model,
        "recall": {
            k: [v.hits, v.questions, round(v.recall, 3), v.tainted]
            for k, v in retrieval.scores.items()
        },
        "facts_by_lang": retrieval.by_lang,
        "fused_recall": {
            k: [v.hits, v.questions, round(v.recall, 3), v.tainted]
            for k, v in fused.scores.items()
        },
        "fused_facts_by_lang": fused.by_lang,
        "probe": {
            "langs": list(LANGS),
            "top1": [[round(float(x), 2) for x in row] for row in probe],
            "cross_mean": round(off_diagonal_mean(probe), 3),
        },
        "texts_per_s": round(speed, 1),
        "load_rss_mb": round(loaded - before, 1),
        "peak_rss_mb": round(rss_mb() - before, 1),
        "retrieval_s": round(seconds, 1),
    }


def keyword_baseline(data: m.MemorySet) -> dict[str, Any]:
    """The free keyword baseline, scored the same way."""
    retrieval = score_retrieval(data, m.KeywordBaseline())
    return {
        "model": "keyword baseline",
        "recall": {
            k: [v.hits, v.questions, round(v.recall, 3), v.tainted]
            for k, v in retrieval.scores.items()
        },
        "facts_by_lang": retrieval.by_lang,
    }


def main(argv: Sequence[str] | None = None) -> None:
    """Score every candidate and print the results as JSON lines."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument(
        "--only",
        help="one model name (run each in its own process for clean memory numbers)",
    )
    parser.add_argument("--baseline", action="store_true", help="the keyword baseline")
    args = parser.parse_args(argv)

    from jarvis_embedder.__main__ import verify
    from jarvis_embedder.models import MODELS
    from jarvis_embedder.onnx_model import OnnxEmbedder

    data = m.load()
    sentences = probe_sentences()
    if args.baseline:
        print(json.dumps(keyword_baseline(data)), flush=True)
    for spec in MODELS.values():
        if args.only and spec.name != args.only:
            continue
        folder = args.models / spec.folder

        def load(folder: Path = folder, spec: Any = spec) -> Embedder:
            # The pinned files' checked bytes, or stop.
            return OnnxEmbedder(verify(folder, spec.pinned), spec, threads=args.threads)

        print(json.dumps(evaluate(spec.name, load, data, sentences)), flush=True)


if __name__ == "__main__":
    main()
