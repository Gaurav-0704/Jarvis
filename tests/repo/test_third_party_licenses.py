"""The third-party licence list is current and every licence is allowed
(Phase 11 slice 2, #275; owner decision D8)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def lic() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "third_party_licenses", ROOT / "infra/scripts/third_party_licenses.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_every_shipped_licence_is_allowed_or_reviewed(lic: ModuleType) -> None:
    rows = lic.python_packages() + lic.npm_packages()
    assert len(rows) > 100  # control: both sources were read
    assert lic.problems(rows) == []
    assert not [r for r in rows if r[2] in ("UNKNOWN", "NOT INSTALLED")]


def test_the_committed_list_is_current(lic: ModuleType) -> None:
    text = lic.render(lic.python_packages(), lic.npm_packages())
    committed = (ROOT / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")
    assert committed == text, "run python infra/scripts/third_party_licenses.py --write"


@pytest.mark.parametrize(
    ("licence", "ok"),
    [
        ("MIT", True),
        ("(MIT OR CC0-1.0)", True),
        ("(BSD-3-Clause OR GPL-2.0)", True),  # the permissive side may be chosen
        ("Apache-2.0 AND MIT", True),
        ("GPL-3.0-only", False),
        ("AGPL-3.0-or-later", False),
        ("MIT AND GPL-3.0-only", False),  # every side of AND must be allowed
        ("UNKNOWN", False),
        ("SSPL-1.0", False),
    ],
)
def test_licence_expressions(lic: ModuleType, licence: str, ok: bool) -> None:
    assert lic.allowed(licence) is ok


def test_an_unreviewed_copyleft_package_is_a_problem(lic: ModuleType) -> None:
    assert lic.problems([("somelib", "1.0", "GPL-3.0-only")]) == [
        "somelib 1.0: GPL-3.0-only"
    ]
    # The reviewed exception covers only the named package.
    assert lic.problems([("psycopg", "3.2", "LGPL-3.0-only")]) == []
    assert lic.problems([("otherlib", "1", "LGPL-3.0-only")])


def test_copied_data_is_allowed_and_ships_its_licence(lic: ModuleType) -> None:
    """#448: data copied into the repo carries its licence text, and the
    licence is on the allowed list."""
    assert lic.DATA  # control: there is data to check
    for what, _source, licence, here, text in lic.DATA:
        assert lic.allowed(licence), what
        for path in (here, text):
            assert (ROOT / path.strip("`")).is_file(), path
