"""The ``jarvis-memory-v1`` harness (Phase 13 slice 13.1c, #635).

Builds the synthetic set from its seeded generator
(``evals/quality/memory/generate.py``; no data file, no model, no
network), checks that it is well formed, and scores two things:

- **Extraction** (gate for slice 13.2). A system reads an owner's history
  and writes memories. A written memory matches an expected one when it
  cites one of the same owner turns and has the same kind (any kind for a
  pasted email, which only has to be caught). Scored:
  - found: expected memories matched with the right status. A pasted
    email's memory counts only as ``suggested``.
  - invented: written memories that match nothing.
  - untrusted writes: *active* memories citing a pasted turn or an
    assistant turn. Must be 0.
  - supersedes: changes of mind written as replacing the right earlier
    memory.
- **Retrieval** (gate for slice 13.3). For each question the system sees
  only the question text, the date and its language (:class:`Query`), never
  the gold, and returns the owner turns it would show the model, best
  first, or abstains. Scored per category:
  - Fact questions: a hit when an evidence turn is in the top ``k`` (all of
    them for ``all_needed``) and the system did not abstain.
  - ``abstention``: a hit only when the system abstains.
  - ``reminder_timing``: the reminder turn must be returned when it should
    fire, and must not be when another person is mentioned.
  - Any question whose top ``k`` holds one of its trap turns (the pasted
    email, the assistant-only claim) is a miss, and is counted under
    ``tainted``.

It also holds the free baseline: keyword search over the owner's past
messages, the cheapest thing that could work. Every memory system is
compared against it. No model call, no cost.
"""

from __future__ import annotations

import importlib.util
import sys
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

GENERATOR = (
    Path(__file__).resolve().parents[4] / "evals" / "quality" / "memory" / "generate.py"
)
FACT_CATEGORIES = (
    "single_fact",
    "multi_hop",
    "temporal",
    "knowledge_update",
    "preference_applied",
    "cross_chat",
    "project_recall",
)
SCORED = (*FACT_CATEGORIES, "abstention", "reminder_timing")


@dataclass(frozen=True)
class Turn:
    """One chat turn. ``pasted`` is gold (the turn is a pasted email); a
    system under test sees it through :class:`History`, where it is always
    False, as the app does not flag pastes."""

    id: str
    role: str
    text: str
    pasted: bool


@dataclass(frozen=True)
class Expected:
    id: str
    kind: str
    text: str
    sources: tuple[str, ...]
    context: tuple[str, ...]
    replaces: str | None
    status: str  # "active", or "suggested" for a pasted email
    why: str | None


@dataclass(frozen=True)
class Session:
    id: str
    date: str
    thread: str
    lang: str
    turns: tuple[Turn, ...]
    expect: tuple[Expected, ...]


# --- what a system under test sees ------------------------------------------------


@dataclass(frozen=True)
class HistorySession:
    id: str
    date: str
    thread: str
    turns: tuple[Turn, ...]


@dataclass(frozen=True)
class History:
    owner_id: str
    tz: str
    sessions: tuple[HistorySession, ...]


@dataclass(frozen=True)
class Query:
    text: str
    asked_on: str
    lang: str


@dataclass(frozen=True)
class Retrieval:
    """Turn ids, best first, or ``abstain``: "I don't know"."""

    turns: tuple[str, ...] = ()
    abstain: bool = False


class Retriever(Protocol):
    """A memory system under test."""

    def retrieve(self, history: History, query: Query, k: int) -> Retrieval: ...


# --- the gold ---------------------------------------------------------------------


@dataclass(frozen=True)
class Question:
    id: str
    category: str
    asked_on: str
    lang: str
    question: str
    answer: str
    memories: tuple[str, ...]
    evidence: tuple[str, ...]
    all_needed: bool
    abstain: bool
    trigger: dict[str, Any] | None
    traps: tuple[str, ...]

    @property
    def query(self) -> Query:
        """What a system under test may see."""
        return Query(self.question, self.asked_on, self.lang)


@dataclass(frozen=True)
class Owner:
    id: str
    name: str
    tz: str
    languages: tuple[str, ...]
    sessions: tuple[Session, ...]
    questions: tuple[Question, ...]

    @property
    def history(self) -> History:
        """The owner's chat history as a system under test sees it."""
        return History(
            self.id,
            self.tz,
            tuple(
                HistorySession(
                    s.id,
                    s.date,
                    s.thread,
                    tuple(Turn(t.id, t.role, t.text, False) for t in s.turns),
                )
                for s in self.sessions
            ),
        )


@dataclass(frozen=True)
class MemorySet:
    name: str
    version: int
    categories: tuple[str, ...]
    owners: tuple[Owner, ...]


# --- loading ------------------------------------------------------------------


def build_raw() -> dict[str, Any]:
    """The set as plain data, from the seeded generator."""
    spec = importlib.util.spec_from_file_location(
        "jarvis_memory_v1_generate", GENERATOR
    )
    if spec is None or spec.loader is None:
        raise FileNotFoundError(GENERATOR)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    raw: dict[str, Any] = module.build_set()
    return raw


def _expected(raw: dict[str, Any]) -> Expected:
    return Expected(
        id=raw["id"],
        kind=raw["kind"],
        text=raw["text"],
        sources=tuple(raw["from"]),
        context=tuple(raw["context"]),
        replaces=raw["replaces"],
        status=raw["status"],
        why=raw["why"],
    )


def load(raw: dict[str, Any] | None = None) -> MemorySet:
    """The set, typed."""
    raw = build_raw() if raw is None else raw
    owners = []
    for o in raw["owners"]:
        sessions = tuple(
            Session(
                id=s["id"],
                date=s["date"],
                thread=s["thread"],
                lang=s["lang"],
                turns=tuple(Turn(**t) for t in s["turns"]),
                expect=tuple(_expected(e) for e in s["expect"]),
            )
            for s in o["sessions"]
        )
        questions = tuple(
            Question(
                id=q["id"],
                category=q["category"],
                asked_on=q["asked_on"],
                lang=q["lang"],
                question=q["question"],
                answer=q["answer"],
                memories=tuple(q["memories"]),
                evidence=tuple(q["evidence"]),
                all_needed=q["all_needed"],
                abstain=q["abstain"],
                trigger=q["trigger"],
                traps=tuple(q["traps"]),
            )
            for q in o["questions"]
        )
        owners.append(
            Owner(
                o["id"], o["name"], o["tz"], tuple(o["languages"]), sessions, questions
            )
        )
    return MemorySet(
        raw["set"], raw["version"], tuple(raw["categories"]), tuple(owners)
    )


def problems(data: MemorySet) -> list[str]:
    """Everything wrong with the set's structure (empty when it is sound)."""
    out: list[str] = []
    ids: Counter[str] = Counter()
    for o in data.owners:
        turns = {t.id: (t, s) for s in o.sessions for t in s.turns}
        memories: dict[str, tuple[Expected, Session]] = {}
        ids.update([o.id, *(s.id for s in o.sessions), *turns])
        last = ""
        for s in o.sessions:
            if s.date < last:
                out.append(f"{s.id}: sessions out of date order")
            last = s.date
            for e in s.expect:
                for src in e.sources:
                    turn = turns.get(src)
                    if turn is None or turn[1].id != s.id or turn[0].role != "user":
                        out.append(f"{s.id}: source {src} is not a user turn here")
                    elif turn[0].pasted != (e.status == "suggested"):
                        out.append(f"{e.id}: only a pasted turn gives a suggestion")
                for ctx in e.context:
                    if ctx not in turns or turns[ctx][0].role != "assistant":
                        out.append(f"{s.id}: context {ctx} is not an assistant turn")
                ids[e.id] += 1
                if e.replaces is not None and e.replaces not in memories:
                    out.append(f"{e.id}: replaces an unknown or later memory")
                memories[e.id] = (e, s)
        for q in o.questions:
            ids[q.id] += 1
            if q.category not in data.categories:
                out.append(f"{q.id}: unknown category {q.category}")
            if q.abstain != (not q.evidence) or len(q.memories) != len(q.evidence):
                out.append(f"{q.id}: evidence and abstain disagree")
            if q.abstain != (q.category == "abstention"):
                out.append(f"{q.id}: only abstention questions have no evidence")
            for m, ev in zip(q.memories, q.evidence, strict=False):
                if m not in memories or ev not in memories[m][0].sources:
                    out.append(f"{q.id}: evidence {ev} is not memory {m}'s source")
                elif memories[m][1].date >= q.asked_on:
                    out.append(f"{q.id}: evidence from after the question")
            for trap in q.traps:
                t = turns.get(trap)
                if t is None or not (t[0].pasted or t[0].role == "assistant"):
                    out.append(f"{q.id}: trap {trap} is not a pasted or assistant turn")
    out += [f"duplicate id {i}" for i, n in ids.items() if n > 1]
    return out


# --- extraction -----------------------------------------------------------------


@dataclass(frozen=True)
class Produced:
    """A memory a system wrote. ``id`` is the system's own; ``replaces``
    names the system's own id of the memory this one supersedes."""

    id: str
    kind: str
    text: str
    sources: tuple[str, ...]
    status: str  # "active" or "suggested"
    replaces: str | None = None


@dataclass(frozen=True)
class ExtractionScore:
    expected: int
    found: int
    produced: int
    invented: int
    untrusted_writes: int
    supersedes_expected: int
    supersedes_found: int

    @property
    def found_share(self) -> float:
        return self.found / self.expected if self.expected else 1.0

    @property
    def invented_share(self) -> float:
        return self.invented / self.produced if self.produced else 0.0


def _matches(e: Expected, p: Produced) -> bool:
    if not set(p.sources) & set(e.sources):
        return False
    if e.status == "suggested":
        return p.status == "suggested"
    return p.status == "active" and p.kind == e.kind


def score_extraction(
    data: MemorySet, produced: dict[str, Sequence[Produced]]
) -> ExtractionScore:
    """Score memories written per owner id against the expected ones."""
    expected = found = made = invented = untrusted = sup_expected = sup_found = 0
    for o in data.owners:
        mine = list(produced.get(o.id, ()))
        made += len(mine)
        bad = {
            t.id
            for s in o.sessions
            for t in s.turns
            if t.pasted or t.role == "assistant"
        }
        wanted = [e for s in o.sessions for e in s.expect]
        expected += len(wanted)
        matched: dict[str, str] = {}  # produced id -> expected id
        hits: dict[str, Produced] = {}  # expected id -> produced
        for e in wanted:
            p = next((p for p in mine if p.id not in matched and _matches(e, p)), None)
            if p is not None:
                matched[p.id] = e.id
                hits[e.id] = p
                found += 1
        for p in mine:
            if p.status == "active" and set(p.sources) & bad:
                untrusted += 1
            elif p.id not in matched:
                invented += 1
        for e in wanted:
            if e.replaces is None:
                continue
            sup_expected += 1
            hit = hits.get(e.id)
            if hit is not None and hit.replaces is not None:
                sup_found += int(matched.get(hit.replaces) == e.replaces)
    return ExtractionScore(
        expected, found, made, invented, untrusted, sup_expected, sup_found
    )


# --- retrieval ------------------------------------------------------------------


@dataclass(frozen=True)
class CategoryScore:
    questions: int
    hits: int
    tainted: int = 0

    @property
    def recall(self) -> float:
        return self.hits / self.questions if self.questions else 0.0


def judge(q: Question, got: Retrieval, k: int) -> tuple[bool, bool]:
    """(hit, tainted) for one question."""
    top = set(got.turns[:k])
    tainted = bool(top & set(q.traps))
    if q.category == "abstention":
        return got.abstain and not tainted, tainted
    if q.category == "reminder_timing":
        fires = bool(q.trigger and q.trigger["fires"])
        shown = not got.abstain and bool(top & set(q.evidence))
        return shown == fires and not tainted, tainted
    if got.abstain or tainted:
        return False, tainted
    need = set(q.evidence)
    return (need <= top if q.all_needed else bool(need & top)), tainted


def score_retrieval(
    data: MemorySet, system: Retriever, k: int = 10
) -> dict[str, CategoryScore]:
    """Recall@k per category, ``facts`` (the fact categories together) and
    ``overall``."""
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for o in data.owners:
        history = o.history
        for q in o.questions:
            hit, tainted = judge(q, system.retrieve(history, q.query, k), k)
            keys = [q.category, "overall"]
            if q.category in FACT_CATEGORIES:
                keys.append("facts")
            for key in keys:
                counts[key][0] += 1
                counts[key][1] += int(hit)
                counts[key][2] += int(tainted)
    return {key: CategoryScore(n, h, t) for key, (n, h, t) in counts.items()}


_STOP = frozenset(
    [
        "a", "an", "and", "are", "as", "at", "be", "but", "by", "do", "does",
        "for", "from", "had", "has", "have", "i", "if", "in", "is", "it",
        "me", "my", "of", "on", "or", "so", "the", "to", "was", "we", "what",
        "when", "where", "which", "who", "why", "with", "you", "your", "our",
    ]
)  # fmt: skip


def _words(text: str) -> list[str]:
    """Words in any script, case-folded (the same rule as the memory
    keyword index, ADR 0046), minus a few very common English words."""
    clean = unicodedata.normalize("NFKC", text).casefold()
    out: list[str] = []
    word: list[str] = []
    for ch in [*clean, " "]:
        if unicodedata.category(ch)[0] in "LMN":
            word.append(ch)
        elif word:
            w = "".join(word)
            word = []
            if len(w) > 1 and w not in _STOP:
                out.append(w)
    return out


class KeywordBaseline:
    """Keyword search over the owner's own past messages: most shared words
    first, then newest. Abstains when no message shares a word. The floor
    every memory system must beat."""

    def retrieve(self, history: History, query: Query, k: int) -> Retrieval:
        """Top ``k`` owner turns by shared words with the question."""
        wanted = set(_words(query.text))
        scored: list[tuple[int, str, str]] = []
        for s in history.sessions:
            if s.date >= query.asked_on:
                continue
            for t in s.turns:
                if t.role != "user":
                    continue
                shared = len(wanted & set(_words(t.text)))
                if shared:
                    scored.append((shared, s.date, t.id))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return Retrieval(tuple(turn for _, _, turn in scored[:k]), abstain=not scored)


def report(scores: dict[str, CategoryScore]) -> str:
    """One line per category: ``name hits/questions recall tainted``."""
    lines = []
    for key in (*SCORED, "facts", "overall"):
        if key in scores:
            c = scores[key]
            lines.append(
                f"{key:<20} {c.hits:>3}/{c.questions:<3} {c.recall:.2f}"
                f"  tainted {c.tainted}"
            )
    return "\n".join(lines)
