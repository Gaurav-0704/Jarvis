"""The DLP redaction eval runs in CI (#155): the cases stay well formed and
today's regex filter never scores below its recorded baseline."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "dlp_eval", Path(__file__).parent / "dlp_eval.py"
)
assert _spec and _spec.loader
dlp_eval = importlib.util.module_from_spec(_spec)
sys.modules["dlp_eval"] = dlp_eval  # dataclasses look their module up here
_spec.loader.exec_module(dlp_eval)

# Recorded 2026-12-05 on main 23a8017 (regex filter v0). Raise these when
# the filter improves; never lower them.
BASELINE_CAUGHT = 18
BASELINE_KEPT = 68


def test_cases_are_well_formed() -> None:
    cases = dlp_eval.load()
    assert len(cases) >= 50
    assert {c["category"] for c in cases} == {
        "password",
        "pin_otp",
        "account",
        "gov_id",
        "card",
        "address",
        "keep",
    }


def test_the_regex_filter_does_not_regress() -> None:
    scores = dlp_eval.score(dlp_eval.baseline(), dlp_eval.load())
    assert scores["all"].caught >= BASELINE_CAUGHT, dlp_eval.report(scores)
    assert scores["all"].kept >= BASELINE_KEPT, dlp_eval.report(scores)


def test_the_scorer_counts_both_ways() -> None:
    """Controls: a redactor that removes everything catches every secret and
    keeps nothing; one that changes nothing catches nothing and keeps all."""
    cases = dlp_eval.load()
    everything = dlp_eval.score(lambda _t: "", cases)["all"]
    nothing = dlp_eval.score(lambda t: t, cases)["all"]
    assert everything.recall == 1.0 and everything.kept == 0
    assert nothing.caught == 0 and nothing.kept_rate == 1.0
