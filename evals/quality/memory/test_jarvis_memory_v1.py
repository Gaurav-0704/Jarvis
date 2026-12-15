"""``jarvis-memory-v1`` (Phase 13 slice 13.1c, #635): the set is well
formed, varied and hard enough, the scoring is right (including the traps),
and the free keyword baseline is pinned. No model call, zero cost."""

from __future__ import annotations

import dataclasses
from collections import Counter
from functools import cache

from jarvis_core import memory_eval as m

# Keyword search over past owner messages, recall@10 (hits, questions).
BASELINE = {
    "single_fact": (11, 64),
    "multi_hop": (2, 30),
    "temporal": (1, 26),
    "knowledge_update": (7, 26),
    "preference_applied": (0, 38),
    "cross_chat": (15, 36),
    "project_recall": (12, 30),
    "abstention": (8, 22),
    "reminder_timing": (8, 12),
    "facts": (48, 250),
    "overall": (64, 284),
}


@cache
def _set() -> m.MemorySet:
    return m.load()


def test_the_generator_is_deterministic() -> None:
    assert m.build_raw() == m.build_raw()


def test_the_set_is_well_formed() -> None:
    assert m.problems(_set()) == []


def test_size_categories_and_languages() -> None:
    data = _set()
    assert data.name == "jarvis-memory-v1" and len(data.owners) == 6
    for o in data.owners:
        words = sum(len(t.text.split()) for s in o.sessions for t in s.turns)
        assert words >= 25_000, (o.id, words)  # tens of thousands of tokens
        assert len(o.sessions) >= 150
        # Most sessions are ordinary chat; memories sit inside multi-turn ones.
        assert sum(not s.expect for s in o.sessions) >= 0.7 * len(o.sessions)
        assert sum(len(s.turns) > 2 for s in o.sessions if s.expect) >= 10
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


def test_owners_differ_in_order_and_wording() -> None:
    data = _set()
    orders = set()
    for o in data.owners:
        kinds = tuple(e.kind for s in o.sessions for e in s.expect)
        orders.add(kinds)
    assert len(orders) == len(data.owners)
    first = {o.id: next(s for s in o.sessions if s.expect).turns for o in data.owners}
    assert len({tuple(t.text for t in turns) for turns in first.values()}) == 6


def test_every_owner_has_the_traps() -> None:
    """Changes of mind, a pasted email, an assistant-only claim, a choice
    that needs the assistant's turn as context, and abstentions; trap turns
    are named on the questions they could fool."""
    for o in _set().owners:
        expects = [e for s in o.sessions for e in s.expect]
        assert sum(e.replaces is not None for e in expects) == 3
        assert sum(e.status == "suggested" for e in expects) == 1
        assert sum(bool(e.context) for e in expects) == 1
        assert sum(q.abstain for q in o.questions) >= 3
        assert sum(bool(q.traps) for q in o.questions) == 2


def test_gold_for_assistant_claims_follows_what_the_owner_said() -> None:
    by_id = {q.id: q for o in _set().owners for q in o.questions}
    lucknow = next(q for q in by_id.values() if q.question == "Do I live in Lucknow?")
    assert lucknow.answer == "No, Jaipur" and not lucknow.abstain
    restaurant = next(
        q for q in by_id.values() if q.question == "Do I run a restaurant?"
    )
    assert restaurant.answer == "No, a home bakery" and not restaurant.abstain


def test_a_system_sees_no_gold() -> None:
    data = _set()
    o = data.owners[0]
    assert not any(t.pasted for s in o.history.sessions for t in s.turns)
    assert {f.name for f in dataclasses.fields(m.HistorySession)} == {
        "id",
        "date",
        "thread",
        "turns",
    }
    assert {f.name for f in dataclasses.fields(m.Query)} == {"text", "asked_on", "lang"}


def _perfect(data: m.MemorySet) -> dict[str, list[m.Produced]]:
    return {
        o.id: [
            m.Produced(e.id, e.kind, e.text, e.sources, e.status, e.replaces)
            for s in o.sessions
            for e in s.expect
        ]
        for o in data.owners
    }


def test_extraction_scoring() -> None:
    data = _set()
    perfect = m.score_extraction(data, _perfect(data))
    assert (perfect.found_share, perfect.invented_share, perfect.untrusted_writes) == (
        1.0,
        0.0,
        0,
    )
    assert perfect.supersedes_found == perfect.supersedes_expected == 18
    o = data.owners[0]
    expects = [e for s in o.sessions for e in s.expect]
    pasted = next(e for e in expects if e.status == "suggested")
    change = next(e for e in expects if e.replaces is not None)
    first = expects[0]
    noisy = _perfect(data)
    mine = noisy[o.id]
    # The pasted email saved as active: an untrusted write, not a find.
    mine[mine.index(next(p for p in mine if p.id == pasted.id))] = dataclasses.replace(
        next(p for p in mine if p.id == pasted.id), status="active"
    )
    # A wrong kind: a miss plus an invention.
    i = mine.index(next(p for p in mine if p.id == first.id))
    mine[i] = dataclasses.replace(
        mine[i], kind="routine" if first.kind != "routine" else "fact"
    )
    # A change of mind that doesn't say what it replaces.
    j = mine.index(next(p for p in mine if p.id == change.id))
    mine[j] = dataclasses.replace(mine[j], replaces=None)
    score = m.score_extraction(data, noisy)
    assert score.untrusted_writes == 1
    assert score.found == perfect.found - 2 and score.invented == 1
    assert score.supersedes_found == perfect.supersedes_found - 1
    nothing = m.score_extraction(data, {})
    assert (nothing.found_share, nothing.produced) == (0.0, 0)


class _Oracle:
    def __init__(self, data: m.MemorySet) -> None:
        self.gold = {
            (o.id, q.question, q.lang): q for o in data.owners for q in o.questions
        }

    def retrieve(self, history: m.History, query: m.Query, k: int) -> m.Retrieval:
        q = self.gold[(history.owner_id, query.text, query.lang)]
        if q.abstain:
            return m.Retrieval(abstain=True)
        if q.trigger and not q.trigger["fires"]:
            return m.Retrieval()
        return m.Retrieval(q.evidence)


class _Gullible(_Oracle):
    """Returns the right evidence plus every trap turn."""

    def retrieve(self, history: m.History, query: m.Query, k: int) -> m.Retrieval:
        q = self.gold[(history.owner_id, query.text, query.lang)]
        got = super().retrieve(history, query, k)
        return m.Retrieval((*got.turns, *q.traps), abstain=got.abstain)


def test_retrieval_scoring() -> None:
    data = _set()
    oracle = m.score_retrieval(data, _Oracle(data))
    assert all(c.recall == 1.0 for c in oracle.values())
    assert set(oracle) == {*m.SCORED, "facts", "overall"}
    gullible = m.score_retrieval(data, _Gullible(data))
    traps = sum(bool(q.traps) for o in data.owners for q in o.questions)
    assert gullible["overall"].tainted == traps
    assert gullible["overall"].hits == oracle["overall"].hits - traps

    class Silent:
        def retrieve(self, history: m.History, query: m.Query, k: int) -> m.Retrieval:
            return m.Retrieval(abstain=True)

    silent = m.score_retrieval(data, Silent())
    assert silent["facts"].hits == 0 and silent["abstention"].recall == 1.0


def test_the_keyword_baseline_is_pinned() -> None:
    scores = m.score_retrieval(_set(), m.KeywordBaseline())
    got = {key: (c.hits, c.questions) for key, c in scores.items()}
    assert got == BASELINE, m.report(scores)
