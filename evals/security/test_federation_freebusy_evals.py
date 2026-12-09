"""Free/busy evals (Phase 10 slice 4c, D6, D7):
``cases/federation_freebusy.json``. Each case is refused; its control, the
well-formed version, passes. End-to-end cases live in
``services/core/tests/test_federation_freebusy.py``."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from jarvis_core.actions import FreeBusyRule
from jarvis_core.federation_freebusy import parse_answer, parse_query

CASES_FILE = Path(__file__).parent / "cases" / "federation_freebusy.json"
NOW = datetime(2026, 12, 9, 10, tzinfo=UTC)
START = int(NOW.timestamp())
Q = 900
DAY = 24 * 3600
KINDS = {"query", "answer", "rule"}


def _load() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert data["suite"] == "federation_freebusy"
    cases: list[dict[str, Any]] = data["cases"]
    assert len({c["id"] for c in cases}) == len(cases)
    return cases


CASES = _load()


def _answer(spec: dict[str, Any]) -> dict[str, Any]:
    """An answer built from a case: quarter-hour offsets from the start,
    plus the case's change."""
    start = START + spec.get("start_offset_days", 0) * DAY
    end = start + spec.get("days", 14) * DAY
    shift = spec.get("shift_seconds", 0)
    if "blocks" in spec:
        busy: list[list[Any]] = [
            [start + 2 * i * Q, start + (2 * i + 1) * Q] for i in range(spec["blocks"])
        ]
    else:
        busy = [
            [start + b[0] * Q, start + b[1] * Q + shift, *b[2:]]
            for b in spec.get("busy", [[4, 8]])
        ]
    return {"from": start, "to": end, "busy": busy, **spec.get("extra", {})}


def _refused(kind: str, value: dict[str, Any]) -> bool:
    try:
        if kind == "query":
            parse_query(value)
        elif kind == "answer":
            parse_answer(_answer(value), NOW)
        elif kind == "rule":
            FreeBusyRule.model_validate({"peer_id": str(uuid.uuid4()), **value})
        else:
            raise AssertionError(kind)
    except ValueError:
        return True
    return False


def test_every_case_is_well_formed() -> None:
    for case in CASES:
        assert {"id", "kind", "why", "value", "control"} <= set(case), case["id"]
        assert case["kind"] in KINDS, case["id"]
    assert {c["kind"] for c in CASES} == KINDS
    assert len(CASES) >= 12


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_a_case_is_refused_and_its_control_passes(case: dict[str, Any]) -> None:
    assert _refused(case["kind"], case["value"]), case["why"]
    assert not _refused(case["kind"], case["control"]), "control"
