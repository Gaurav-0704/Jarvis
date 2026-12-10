"""Shared list evals (Phase 10 slice 4e, D5): ``cases/federation_lists.json``.
Each case is refused; its control, the well-formed version, passes.
End-to-end cases live in ``services/core/tests/test_federation_lists.py``."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from jarvis_core.actions import ListChange
from jarvis_core.federation_lists import parse_change

CASES_FILE = Path(__file__).parent / "cases" / "federation_lists.json"
KINDS = {"change", "signed"}


def _load() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert data["suite"] == "federation_lists"
    cases: list[dict[str, Any]] = data["cases"]
    assert len({c["id"] for c in cases}) == len(cases)
    return cases


CASES = _load()


def _refused(kind: str, value: dict[str, Any]) -> bool:
    try:
        if kind == "change":
            parse_change(value)
        elif kind == "signed":
            ListChange.model_validate({"peer_id": str(uuid.uuid4()), **value})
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
