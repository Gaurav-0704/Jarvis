"""Meeting evals (Phase 10 slice 4d, D8): ``cases/federation_meetings.json``.
Each case is refused; its control, the well-formed version, passes.
End-to-end cases live in ``services/core/tests/test_federation_meetings.py``."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from jarvis_core.actions import MeetingRequest
from jarvis_core.federation_meetings import parse_reply, parse_request

CASES_FILE = Path(__file__).parent / "cases" / "federation_meetings.json"
NOW = datetime(2026, 12, 9, 10, tzinfo=UTC)
START = int(NOW.timestamp())
KINDS = {"request", "reply", "hold"}


def _load() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert data["suite"] == "federation_meetings"
    cases: list[dict[str, Any]] = data["cases"]
    assert len({c["id"] for c in cases}) == len(cases)
    return cases


CASES = _load()


def _request(spec: dict[str, Any]) -> dict[str, Any]:
    """Whole-second times are offsets from now; anything else is sent as
    it is."""
    return {
        k: START + v if isinstance(v, int) and not isinstance(v, bool) else v
        for k, v in spec.items()
    }


def _hold(spec: dict[str, Any]) -> dict[str, Any]:
    """A signed hold: a well-formed one, changed by the case."""
    change = dict(spec)
    start = NOW + timedelta(minutes=change.pop("start_minutes", 60))
    end = start + timedelta(minutes=change.pop("minutes", 60))
    return {
        "peer_id": str(uuid.uuid4()),
        "title": "Meeting with Bob",
        "start": start.isoformat(),
        "end": end.isoformat(),
        "time_zone": "UTC",
        **change,
    }


def _refused(kind: str, value: dict[str, Any]) -> bool:
    try:
        if kind == "request":
            parse_request(_request(value), NOW)
        elif kind == "reply":
            parse_reply(value)
        elif kind == "hold":
            MeetingRequest.model_validate(_hold(value))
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
