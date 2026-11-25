"""The skip guard: CI fails on any skip not on the allowlist."""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

pytest_plugins = ["pytester"]


def _run(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, strict: bool
) -> pytest.RunResult:
    pytester.makepyfile(
        test_sample="""
import pytest

def test_runs():
    assert True

@pytest.mark.skipif(True, reason="no git here")
def test_skipped():
    pass
"""
    )
    if strict:
        monkeypatch.setenv("JARVIS_STRICT_SKIPS", "1")
    else:
        monkeypatch.delenv("JARVIS_STRICT_SKIPS", raising=False)
    return pytester.runpytest_subprocess(
        "-p", "skip_guard", "-p", "no:cacheprovider", "-o", "addopts="
    )


def test_strict_mode_fails_on_an_unexpected_skip(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "services/core/tests/support"))
    result = _run(pytester, monkeypatch, strict=True)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["*Unexpected skips*", "*test_skipped*no git here*"])


def test_skips_are_fine_outside_ci(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "services/core/tests/support"))
    result = _run(pytester, monkeypatch, strict=False)
    assert result.ret == pytest.ExitCode.OK  # control: same tests, not strict
    result.assert_outcomes(passed=1, skipped=1)


def test_the_ci_jobs_run_strict() -> None:
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert ci.count('JARVIS_STRICT_SKIPS: "1"') == 2  # pytest and security evals
    assert "-p skip_guard" in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


def test_the_allowlist_explains_every_entry() -> None:
    import skip_guard

    assert all(len(r) >= 10 for r in skip_guard.ALLOWED_SKIPS.values())
