"""The D4 model eval's own logic (Phase 13.1b, #656), with the CI stand-in
embedder: no model, no network, zero cost. The real models run on the
laptop (``model_eval.py --models ...``)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np

from jarvis_core import memory_eval as m
from jarvis_core.memory.vectors import HashEmbedder

_spec = importlib.util.spec_from_file_location(
    "d4_model_eval", Path(__file__).with_name("model_eval.py")
)
assert _spec is not None and _spec.loader is not None
model_eval = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = model_eval
_spec.loader.exec_module(model_eval)


def test_the_probe_has_every_fact_in_every_form_filled_in() -> None:
    sentences = model_eval.probe_sentences()
    assert list(sentences) == list(model_eval.LANGS)
    facts = set(sentences["en"])
    assert len(facts) == 10
    for lang, by_fact in sentences.items():
        assert set(by_fact) == facts, lang
        for text in by_fact.values():
            assert "{" not in text and "}" not in text, text
    assert "Jaipur" in sentences["te"]["home"]  # names stay as written
    assert "సాయంత్రం" in sentences["te"]["meet_2"]  # glossed words are local


def test_the_probe_scores_a_perfect_and_a_useless_model() -> None:
    sentences = model_eval.probe_sentences()
    facts = sorted(sentences["en"])

    class Oracle:
        model = "oracle"

        def embed(self, texts: list[str], *, query: bool = False) -> np.ndarray:
            out = np.zeros((len(texts), len(facts)), dtype=np.float32)
            for i, text in enumerate(texts):
                fact = next(
                    f
                    for f in facts
                    if any(sentences[lang][f] == text for lang in model_eval.LANGS)
                )
                out[i, facts.index(fact)] = 1.0
            return out

    class Constant:
        model = "constant"

        def embed(self, texts: list[str], *, query: bool = False) -> np.ndarray:
            return np.ones((len(texts), 4), dtype=np.float32)

    perfect = model_eval.score_probe(Oracle(), sentences)
    assert np.allclose(perfect, 1.0)
    useless = model_eval.score_probe(Constant(), sentences)
    # Always the first of ten.
    assert abs(model_eval.off_diagonal_mean(useless) - 0.1) < 1e-6


def test_vector_retrieval_scores_like_the_harness_and_only_sees_the_past() -> None:
    data = m.load()
    result = model_eval.score_retrieval(
        data, model_eval.VectorRetriever(HashEmbedder(384))
    )
    facts = result.scores["facts"]
    assert facts.questions == sum(n for _, n in result.by_lang.values())
    assert set(result.by_lang) == {"en", "hi", "hinglish", "te", "te_rom"}
    assert 0 < facts.hits < facts.questions
    owner = data.owners[0]
    question = owner.questions[0]
    got = model_eval.VectorRetriever(HashEmbedder(64)).retrieve(
        owner.history, question.query, model_eval.K
    )
    dates = {t.id: s.date for s in owner.sessions for t in s.turns}
    assert got.turns and all(dates[t] < question.asked_on for t in got.turns)
