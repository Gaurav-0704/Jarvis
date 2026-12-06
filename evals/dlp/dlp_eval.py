"""DLP redaction eval (#155, owner decision D3): ``cases.json``.

Scores a redactor (text in, redacted text out) on secrets written in prose
and on ordinary text that must survive:

- **recall** per category: share of secret values that no longer appear;
- **kept**: share of keep strings (names, dates, amounts) still present;
  the complement is the false-redaction rate.

The baseline is today's regex filter (``jarvis_guardian.dlp.redact_text``).
A second layer (the local redaction model) ships only if it raises recall
over this baseline without a real cost in kept text.

    python evals/dlp/dlp_eval.py            # baseline report
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CASES_FILE = Path(__file__).parent / "cases.json"
# Written before the #155 rule changes and never used to tune them.
HELDOUT_FILE = Path(__file__).parent / "cases_heldout.json"
Redactor = Callable[[str], str]


def load(path: Path = CASES_FILE) -> list[dict[str, Any]]:
    """The cases, checked for shape."""
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["suite"] == "dlp_redaction"
    categories = set(data["categories"])
    cases: list[dict[str, Any]] = data["cases"]
    ids = [c["id"] for c in cases]
    assert len(set(ids)) == len(ids), "duplicate case id"
    for c in cases:
        assert set(c) == {"id", "category", "text", "secrets", "keep"}, c["id"]
        assert c["category"] in categories, c["id"]
        for s in [*c["secrets"], *c["keep"]]:
            assert s in c["text"], f"{c['id']}: {s!r} is not in the text"
        if c["category"] == "keep":
            assert not c["secrets"], c["id"]
        else:
            assert c["secrets"], c["id"]
    return cases


@dataclass
class Score:
    """Counts for one category (or the whole run)."""

    secrets: int = 0
    caught: int = 0
    keeps: int = 0
    kept: int = 0
    missed: list[str] = field(default_factory=list)  # case ids
    over: list[str] = field(default_factory=list)  # case ids

    @property
    def recall(self) -> float:
        return self.caught / self.secrets if self.secrets else 1.0

    @property
    def kept_rate(self) -> float:
        return self.kept / self.keeps if self.keeps else 1.0


def score(redactor: Redactor, cases: list[dict[str, Any]]) -> dict[str, Score]:
    """Per-category scores plus ``"all"``."""
    out: dict[str, Score] = {"all": Score()}
    for c in cases:
        redacted = redactor(c["text"])
        for bucket in (out.setdefault(c["category"], Score()), out["all"]):
            for s in c["secrets"]:
                bucket.secrets += 1
                if s not in redacted:
                    bucket.caught += 1
                elif c["id"] not in bucket.missed:
                    bucket.missed.append(c["id"])
            for k in c["keep"]:
                bucket.keeps += 1
                if k in redacted:
                    bucket.kept += 1
                elif c["id"] not in bucket.over:
                    bucket.over.append(c["id"])
    return out


def report(scores: dict[str, Score]) -> str:
    """A small table: category, recall, kept, and the ids that failed."""
    lines = ["category   recall        kept          missed / over-redacted"]
    for name, s in sorted(scores.items(), key=lambda kv: (kv[0] == "all", kv[0])):
        lines.append(
            f"{name:<10} {s.caught:>2}/{s.secrets:<2} {s.recall:5.0%}   "
            f"{s.kept:>2}/{s.keeps:<2} {s.kept_rate:5.0%}   "
            f"{','.join(s.missed) or '-'} / {','.join(s.over) or '-'}"
        )
    return "\n".join(lines)


def baseline() -> Redactor:
    """Today's regex filter."""
    from jarvis_guardian.dlp import redact_text

    return redact_text


if __name__ == "__main__":
    print("tuning set (cases.json)")
    print(report(score(baseline(), load())))
    print()
    print("held-out set (cases_heldout.json)")
    print(report(score(baseline(), load(HELDOUT_FILE))))
