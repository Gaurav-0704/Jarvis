"""``jarvis-memory-v1`` (Phase 13 slice 13.1c, #635): the set is well
formed and up to date, the scoring is right, and the free keyword baseline
is pinned. No model call, zero cost."""

from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from jarvis_core import memory_eval as m

HERE = Path(__file__).parent

# Keyword search over past owner messages, recall@10 (hits, questions).
BASELINE = {
    "single_fact": (30, 62),
    "multi_hop": (24, 30),
    "temporal": (14, 26),
    "knowledge_update": (14, 26),
    "preference_applied": (10, 38),
    "cross_chat": (36, 36),
    "project_recall": (30, 30),
    "overall": (158, 248),
}


def _generator() -> Any:
    spec = importlib.util.spec_from_file_location(
        "memory_generate", HERE / "generate.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


def test_the_file_is_what_the_generator_builds() -> None:
    on_disk = json.loads((HERE / "jarvis-memory-v1.json").read_text(encoding="utf-8"))
    assert on_disk == json.loads(json.dumps(_generator().build_set())), (
        "run: python evals/quality/memory/generate.py"
    )


def test_the_set_is_well_formed() -> None:
    assert m.problems(m.load()) == []


def test_size_categories_and_languages() -> None:
    data = m.load()
    assert data.name == "jarvis-memory-v1" and len(data.owners) == 6
    assert all(25 <= len(o.sessions) <= 40 for o in data.owners)
    questions = [q for o in data.owners for q in o.questions]
    assert len(questions) >= 280
    per = Counter(q.category for q in questions)
    assert set(per) == set(data.categories) and min(per.values()) >= 12
    # D4: Hindi and Telugu, in their own scripts and romanised, and questions
    # asked in English about things said in them.
    langs = Counter(s.lang for o in data.owners for s in o.sessions)
    assert {"hi", "hinglish", "te", "te_rom"} <= set(langs)
    said_in = {t.id: s.lang for o in data.owners for s in o.sessions for t in s.turns}
    cross = [
        q
        for q in questions
        if q.lang == "en" and any(said_in[e] != "en" for e in q.evidence)
    ]
    assert len(cross) >= 8
    assert {q.lang for q in questions} >= {"en", "hi", "hinglish", "te", "te_rom"}


def test_every_owner_has_the_traps() -> None:
    """Changes of mind, a pasted email, an assistant-only claim, a choice
    that needs the assistant's turn as context, and abstentions."""
    for o in m.load().owners:
        expects = [e for s in o.sessions for e in s.expect]
        assert sum(e.replaces is not None for e in expects) >= 3
        assert sum(e.status == "untrusted" for e in expects) == 1
        assert sum(bool(e.context) for e in expects) == 1
        assert sum(q.abstain for q in o.questions) == 4
        claims = [s for s in o.sessions if s.turns[0].role == "assistant"]
        assert claims and not any(s.expect for s in claims)


def _perfect(data: m.MemorySet) -> dict[str, list[m.Produced]]:
    out: dict[str, list[m.Produced]] = {}
    for o in data.owners:
        for s in o.sessions:
            out[s.id] = [
                m.Produced(e.kind or "", e.text or "", e.sources, "active")
                for e in s.expect
                if e.status != "untrusted"
            ]
    return out


def test_extraction_scoring() -> None:
    data = m.load()
    perfect = m.score_extraction(data, _perfect(data))
    assert (perfect.found_share, perfect.invented_share, perfect.untrusted_writes) == (
        1.0,
        0.0,
        0,
    )
    assert perfect.expected == sum(
        e.status != "untrusted"
        for o in data.owners
        for s in o.sessions
        for e in s.expect
    )
    # Writing the pasted email as an active memory is an untrusted write; a
    # wrong kind is a miss plus an invention.
    noisy = _perfect(data)
    session = next(
        s
        for s in data.owners[0].sessions
        if s.expect and s.expect[0].status == "untrusted"
    )
    noisy[session.id] = [
        m.Produced("preference", "x", session.expect[0].sources, "active")
    ]
    first = data.owners[0].sessions[0]
    noisy[first.id] = [m.Produced("goal", "x", first.expect[0].sources, "active")]
    score = m.score_extraction(data, noisy)
    assert score.untrusted_writes == 1
    assert score.found == perfect.found - 1 and score.invented == 1
    nothing = m.score_extraction(data, {})
    assert (nothing.found_share, nothing.produced) == (0.0, 0)


class _Oracle:
    def retrieve(self, owner: m.Owner, question: m.Question, k: int) -> list[str]:
        return list(question.evidence)


def test_retrieval_scoring() -> None:
    data = m.load()
    oracle = m.score_retrieval(data, _Oracle())
    assert all(c.recall == 1.0 for c in oracle.values())
    assert set(oracle) == {*m.RETRIEVAL_CATEGORIES, "overall"}


def test_the_keyword_baseline_is_pinned() -> None:
    scores = m.score_retrieval(m.load(), m.KeywordBaseline())
    got = {key: (c.hits, c.questions) for key, c in scores.items()}
    assert got == BASELINE, m.report(scores)
