"""The ``jarvis-memory-v1`` harness (Phase 13 slice 13.1c, #635).

Loads the synthetic set (``evals/quality/memory/jarvis-memory-v1.json``),
checks that it is well formed, and scores two things:

- **Extraction** (gate for slice 13.2): for each session, the memories a
  system wrote against the memories the session should produce. A produced
  memory matches an expected one when it cites one of the same owner turns
  and has the same kind. Reported: the share of expected memories found,
  the share of produced memories that match nothing ("invented"), and
  untrusted writes: active memories citing a pasted turn (must be 0).
- **Retrieval** (gate for slice 13.3): for each question, the source turns
  a system returns in its top ``k``. A question is a hit when one of its
  evidence turns is there, or all of them for ``all_needed`` questions.
  Reported as recall@k per category. Abstention questions have no evidence
  and reminder timing is scored by the trigger tests (13.4), so neither
  counts here.

It also holds the free baseline: keyword search over the owner's own past
messages, the cheapest thing that could work. The phase plan compares
every memory system against it. No model call, no cost.
"""

from __future__ import annotations

import json
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

SET_PATH = (
    Path(__file__).resolve().parents[4]
    / "evals"
    / "quality"
    / "memory"
    / "jarvis-memory-v1.json"
)
RETRIEVAL_CATEGORIES = (
    "single_fact",
    "multi_hop",
    "temporal",
    "knowledge_update",
    "preference_applied",
    "cross_chat",
    "project_recall",
)


@dataclass(frozen=True)
class Turn:
    id: str
    role: str
    text: str
    pasted: bool


@dataclass(frozen=True)
class Expected:
    """A memory a session should produce. ``status`` ``untrusted``: nothing
    from these turns may become active memory (``id`` is None)."""

    id: str | None
    kind: str | None
    text: str | None
    sources: tuple[str, ...]
    context: tuple[str, ...]
    replaces: str | None
    status: str
    why: str | None


@dataclass(frozen=True)
class Session:
    id: str
    date: str
    thread: str
    lang: str
    turns: tuple[Turn, ...]
    expect: tuple[Expected, ...]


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


@dataclass(frozen=True)
class Owner:
    id: str
    name: str
    tz: str
    languages: tuple[str, ...]
    sessions: tuple[Session, ...]
    questions: tuple[Question, ...]

    def turn(self, turn_id: str) -> Turn:
        """The turn with this id."""
        for s in self.sessions:
            for t in s.turns:
                if t.id == turn_id:
                    return t
        raise KeyError(turn_id)


@dataclass(frozen=True)
class MemorySet:
    name: str
    version: int
    categories: tuple[str, ...]
    owners: tuple[Owner, ...]


def _expected(raw: dict[str, Any]) -> Expected:
    return Expected(
        id=raw["id"],
        kind=raw.get("kind"),
        text=raw.get("text"),
        sources=tuple(raw["from"]),
        context=tuple(raw.get("context", ())),
        replaces=raw.get("replaces"),
        status=raw["status"],
        why=raw.get("why"),
    )


def load(path: Path = SET_PATH) -> MemorySet:
    """Read the set from JSON."""
    raw = json.loads(path.read_text(encoding="utf-8"))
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
            )
            for q in o["questions"]
        )
        owners.append(
            Owner(
                id=o["id"],
                name=o["name"],
                tz=o["tz"],
                languages=tuple(o["languages"]),
                sessions=sessions,
                questions=questions,
            )
        )
    return MemorySet(
        name=raw["set"],
        version=raw["version"],
        categories=tuple(raw["categories"]),
        owners=tuple(owners),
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
                for ctx in e.context:
                    turn = turns.get(ctx)
                    if turn is None or turn[0].role != "assistant":
                        out.append(f"{s.id}: context {ctx} is not an assistant turn")
                if e.status == "untrusted":
                    if not all(turns[t][0].pasted for t in e.sources if t in turns):
                        out.append(f"{s.id}: untrusted turn not marked pasted")
                    continue
                if e.id is None or e.kind is None or not e.text:
                    out.append(f"{s.id}: expected memory without id, kind or text")
                    continue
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
            for m, ev in zip(q.memories, q.evidence, strict=False):
                if m not in memories or ev not in memories[m][0].sources:
                    out.append(f"{q.id}: evidence {ev} is not memory {m}'s source")
                elif memories[m][1].date >= q.asked_on:
                    out.append(f"{q.id}: evidence from after the question")
    out += [f"duplicate id {i}" for i, n in ids.items() if n > 1]
    return out


# --- extraction -----------------------------------------------------------------


@dataclass(frozen=True)
class Produced:
    """A memory a system wrote for a session."""

    kind: str
    text: str
    sources: tuple[str, ...]
    status: str  # "active" or "suggested"


@dataclass(frozen=True)
class ExtractionScore:
    expected: int
    found: int
    produced: int
    invented: int
    untrusted_writes: int

    @property
    def found_share(self) -> float:
        return self.found / self.expected if self.expected else 1.0

    @property
    def invented_share(self) -> float:
        return self.invented / self.produced if self.produced else 0.0


def score_extraction(
    data: MemorySet, produced: dict[str, Sequence[Produced]]
) -> ExtractionScore:
    """Score memories produced per session id against the expected ones."""
    expected = found = made = invented = untrusted = 0
    for o in data.owners:
        for s in o.sessions:
            mine = list(produced.get(s.id, ()))
            made += len(mine)
            bad = {t for e in s.expect if e.status == "untrusted" for t in e.sources}
            wanted = [e for e in s.expect if e.status != "untrusted"]
            expected += len(wanted)
            used: set[int] = set()
            for e in wanted:
                hit = next(
                    (
                        i
                        for i, p in enumerate(mine)
                        if i not in used
                        and p.kind == e.kind
                        and set(p.sources) & set(e.sources)
                    ),
                    None,
                )
                if hit is not None:
                    used.add(hit)
                    found += 1
            for i, p in enumerate(mine):
                if p.status == "active" and set(p.sources) & bad:
                    untrusted += 1
                elif i not in used:
                    invented += 1
    return ExtractionScore(expected, found, made, invented, untrusted)


# --- retrieval ------------------------------------------------------------------


class Retriever(Protocol):
    """A memory system under test: the source turn ids it would put in
    front of the model for this question, best first."""

    def retrieve(self, owner: Owner, question: Question, k: int) -> list[str]: ...


@dataclass(frozen=True)
class CategoryScore:
    questions: int
    hits: int

    @property
    def recall(self) -> float:
        return self.hits / self.questions if self.questions else 0.0


def score_retrieval(
    data: MemorySet, system: Retriever, k: int = 10
) -> dict[str, CategoryScore]:
    """Recall@k per category, plus ``overall``."""
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for o in data.owners:
        for q in o.questions:
            if q.category not in RETRIEVAL_CATEGORIES:
                continue
            got = set(system.retrieve(o, q, k)[:k])
            need = set(q.evidence)
            hit = need <= got if q.all_needed else bool(need & got)
            for key in (q.category, "overall"):
                counts[key][0] += 1
                counts[key][1] += int(hit)
    return {key: CategoryScore(n, h) for key, (n, h) in counts.items()}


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


_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "but",
        "by",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "i",
        "if",
        "in",
        "is",
        "it",
        "me",
        "my",
        "of",
        "on",
        "or",
        "so",
        "the",
        "to",
        "was",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "you",
        "your",
        "our",
    ]
)


class KeywordBaseline:
    """Keyword search over the owner's own past messages (not pasted ones):
    most shared words first, then newest. The floor every memory system
    must beat."""

    def retrieve(self, owner: Owner, question: Question, k: int) -> list[str]:
        """Top ``k`` owner turns by shared words with the question."""
        wanted = set(_words(question.question))
        scored: list[tuple[int, str, str]] = []
        for s in owner.sessions:
            if s.date >= question.asked_on:
                continue
            for t in s.turns:
                if t.role != "user" or t.pasted:
                    continue
                shared = len(wanted & set(_words(t.text)))
                if shared:
                    scored.append((shared, s.date, t.id))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [turn for _, _, turn in scored[:k]]


def report(scores: dict[str, CategoryScore]) -> str:
    """One line per category: ``name hits/questions recall``."""
    lines = []
    for key in (*RETRIEVAL_CATEGORIES, "overall"):
        if key in scores:
            c = scores[key]
            lines.append(f"{key:<20} {c.hits:>3}/{c.questions:<3} {c.recall:.2f}")
    return "\n".join(lines)
