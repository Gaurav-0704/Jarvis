"""Verifier eval harness (#62): fixtures, the run, the report, the estimate."""

from __future__ import annotations

import json
import re
import uuid
from collections import Counter
from decimal import Decimal
from typing import Any

import pytest
from jarvis_verify import eval as harness
from jarvis_verify.desk import Stakes, l0
from jarvis_verify.verifier import CHECK_CLOSELY, build_request

from jarvis_agents.fake import FakeProvider, FakeSpendGuard
from jarvis_agents.gateway import Gateway, ProviderCall, ProviderError
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels

MODELS = RoleModels(models=DEFAULT_MODELS)
FIXTURES = harness.load_fixtures()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def test_the_fixture_set_covers_every_error_type_and_has_controls() -> None:
    fs = FIXTURES
    assert len(fs.fixtures) == 30
    kinds: Counter[str | None] = Counter(f.error for f in fs.fixtures)
    want: dict[str | None, int] = {e: 4 for e in harness.ERROR_TYPES}
    want[None] = 10
    assert kinds == want
    bad = sum(len(f.bad) for f in fs.fixtures)
    good = sum(len(f.claims) - len(f.bad) for f in fs.fixtures)
    assert (bad, good) == (20, 15)
    # Seeded errors are for L2: every fixture passes the code checks of L0.
    for f in fs.fixtures:
        known = set(f.source_text)
        assert l0(f.claims, owns=known.__contains__, today=fs.today).passed


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["fixtures"][0].update(extra=1),
        lambda d: d["fixtures"][0].update(error="typo"),
        lambda d: d["fixtures"][0].update(bad=[]),  # seeded but nothing bad
        lambda d: d["fixtures"][20].update(bad=["I1"]),  # clean but marked bad
        lambda d: d["fixtures"][0]["claims"][0].update(sources=["message:nope"]),
        lambda d: d["fixtures"][1].update(id=d["fixtures"][0]["id"]),
    ],
)
def test_malformed_fixtures_are_refused(mutate: object) -> None:
    from importlib import resources

    data = json.loads(
        resources.files("jarvis_verify").joinpath("eval_fixtures.json").read_text()
    )
    mutate(data)  # type: ignore[operator]
    with pytest.raises(harness.FixtureError):
        harness.parse_fixtures(json.dumps(data))


@pytest.mark.parametrize(
    ("k", "n", "lo", "hi"),
    [
        (0, 10, 0.0, 0.2775),
        (10, 10, 0.7225, 1.0),
        (5, 10, 0.2366, 0.7634),
        (19, 20, 0.7639, 0.9911),
        (1, 15, 0.0119, 0.2982),
    ],
)
def test_wilson_interval(k: int, n: int, lo: float, hi: float) -> None:
    ci = harness.wilson(k, n)
    assert ci is not None
    assert ci == pytest.approx((lo, hi), abs=1e-4)


def test_wilson_with_no_trials() -> None:
    assert harness.wilson(0, 0) is None


def _expected() -> dict[str, frozenset[str]]:
    """The seeded claim refs per verifier request (keyed by its content:
    some seeded and clean claims read alike and differ only in sources)."""
    out = {}
    for f in FIXTURES.fixtures:
        request = build_request(
            owner_id=uuid.uuid4(),
            assistant_name=harness.ASSISTANT_NAME,
            stakes=Stakes.ROUTINE,
            today=FIXTURES.today,
            claims=f.claims,
            source_text=f.source_text,
        )
        out[request.messages[0].content.split("<claims>", 1)[1]] = f.bad
    return out


EXPECTED = _expected()
# Requests of clean-01 to clean-09 (the flaky provider fails on these).
CLEAN_09 = {
    key: True
    for key, f in zip(EXPECTED, FIXTURES.fixtures, strict=True)
    if f.id.startswith("clean-0")
}


def _oracle(call: ProviderCall) -> str:
    """A verifier that knows the answers: flags exactly the seeded claims."""
    content = call.messages[0].content
    # L1 flags can mark a claim to check closely; compare without the mark.
    key = content.split("<claims>", 1)[1].replace(CHECK_CLOSELY, "")
    bad = EXPECTED[key]
    refs = dict.fromkeys(re.findall(r"^\[(I\d+)\]", content, re.M))
    return json.dumps(
        {
            "claims": [
                {
                    "ref": ref,
                    "verdict": "unsupported" if ref in bad else "supported",
                    "note": "",
                }
                for ref in refs
            ],
            "confidence": "high",
        }
    )


def _yes(call: ProviderCall) -> str:
    """A verifier that supports everything (catches nothing)."""
    refs = dict.fromkeys(re.findall(r"^\[(I\d+)\]", call.messages[0].content, re.M))
    return json.dumps(
        {
            "claims": [{"ref": r, "verdict": "supported", "note": ""} for r in refs],
            "confidence": "high",
        }
    )


async def _report(provider: FakeProvider) -> dict[str, object]:
    gw = Gateway(MODELS, provider, FakeSpendGuard())
    outcomes = await harness.run(gw, uuid.uuid4(), FIXTURES)
    return harness.summarize(outcomes, MODELS)


@pytest.mark.anyio
async def test_a_perfect_verifier_scores_full_catch_and_no_false_alarms() -> None:
    provider = FakeProvider(responder=_oracle)
    report = await _report(provider)
    assert len(provider.calls) == 60  # 30 fixtures, both tiers
    assert {c.model for c in provider.calls} == {
        DEFAULT_MODELS[Role.VERIFIER],
        DEFAULT_MODELS[Role.VERIFIER_HIGH_STAKES],
    }
    for tier in ("routine", "high"):
        r: dict[str, object] = report[tier]  # type: ignore[assignment]
        assert r["catch"] == {"hits": 20, "n": 20, "rate": 1.0, "ci95": [0.8389, 1.0]}
        assert r["false_alarm"] == {
            "hits": 0,
            "n": 15,
            "rate": 0.0,
            "ci95": [0.0, 0.2039],
        }
        by_error: dict[str, dict[str, object]] = r["catch_by_error"]  # type: ignore[assignment]
        assert set(by_error) == set(harness.ERROR_TYPES)
        assert all(v["hits"] == v["n"] == 4 for v in by_error.values())
        assert r["missed"] == [] and r["false_alarms"] == [] and r["failed_calls"] == []
    assert report["routine"]["model"] == DEFAULT_MODELS[Role.VERIFIER]  # type: ignore[index]
    assert report["high"]["role"] == "verifier_high_stakes"  # type: ignore[index]


@pytest.mark.anyio
async def test_a_verifier_that_supports_everything_catches_nothing() -> None:
    report = await _report(FakeProvider(responder=_yes))
    r: dict[str, object] = report["routine"]  # type: ignore[assignment]
    assert r["catch"]["hits"] == 0 and r["catch"]["n"] == 20  # type: ignore[index]
    assert r["catch"]["ci95"] == [0.0, 0.1611]  # type: ignore[index]
    assert len(r["missed"]) == 20  # type: ignore[arg-type]
    assert r["false_alarm"]["hits"] == 0  # type: ignore[index]


@pytest.mark.anyio
async def test_failed_calls_are_counted_not_scored() -> None:
    boom = ProviderError("unavailable", may_be_billed=False)
    report = await _report(FakeProvider(error=boom))
    r: dict[str, object] = report["high"]  # type: ignore[assignment]
    assert len(r["failed_calls"]) == 30  # type: ignore[arg-type]
    assert r["catch"]["n"] == 0 and r["catch"]["ci95"] is None  # type: ignore[index]


def test_the_worst_case_cost_fits_the_daily_cap() -> None:
    estimate = harness.worst_case_usd(MODELS, uuid.uuid4(), FIXTURES)
    one_tier = harness.worst_case_usd(MODELS, uuid.uuid4(), FIXTURES, [Stakes.ROUTINE])
    assert Decimal(0) < one_tier < estimate < Decimal(5)


def _no(call: ProviderCall) -> str:
    """A verifier that rejects everything (all false alarms on correct claims)."""
    refs = dict.fromkeys(re.findall(r"^\[(I\d+)\]", call.messages[0].content, re.M))
    return json.dumps(
        {
            "claims": [{"ref": r, "verdict": "contradicted", "note": ""} for r in refs],
            "confidence": "low",
        }
    )


@pytest.mark.anyio
async def test_a_verifier_that_rejects_everything_raises_every_false_alarm() -> None:
    report = await _report(FakeProvider(responder=_no))
    r: dict[str, object] = report["routine"]  # type: ignore[assignment]
    assert r["catch"]["hits"] == 20  # type: ignore[index]
    assert r["false_alarm"] == {  # 15/15: Wilson lower bound about 80%
        "hits": 15,
        "n": 15,
        "rate": 1.0,
        "ci95": [0.7961, 1.0],
    }
    assert len(r["false_alarms"]) == 15  # type: ignore[arg-type]


@pytest.mark.anyio
async def test_failed_calls_are_excluded_and_counted() -> None:
    def flaky(call: ProviderCall) -> str:
        # Malformed answers for the clean fixtures' sources (an AgentOutputError).
        key = call.messages[0].content.split("<claims>", 1)[1]
        key = key.replace(CHECK_CLOSELY, "")
        return "not json" if CLEAN_09.get(key, False) else _oracle(call)

    report = await _report(FakeProvider(responder=flaky))
    r: dict[str, object] = report["routine"]  # type: ignore[assignment]
    assert r["complete"] is False
    assert len(r["failed_calls"]) == 9  # type: ignore[arg-type]  # clean-01..09
    assert r["excluded_claims"] == {"seeded": 0, "correct": 9}
    assert r["catch"]["n"] == 20 and r["false_alarm"]["n"] == 6  # type: ignore[index]


@pytest.mark.anyio
async def test_the_report_costs_only_the_evals_own_calls() -> None:
    report = await _report(FakeProvider(responder=_yes))
    r: dict[str, object] = report["high"]  # type: ignore[assignment]
    assert Decimal(r["cost_usd"]) > 0  # type: ignore[arg-type]
    per = Decimal(r["cost_usd"]) / 30  # type: ignore[arg-type]
    assert Decimal(r["cost_per_result_usd"]) == per.quantize(Decimal("0.000001"))  # type: ignore[arg-type]


@pytest.mark.anyio
async def test_a_budget_refusal_mid_run_is_raised_unwrapped() -> None:
    from jarvis_agents.gateway import BudgetExceededError

    gw = Gateway(
        MODELS, FakeProvider(responder=_yes), FakeSpendGuard(limit_usd=Decimal("0.03"))
    )
    with pytest.raises(BudgetExceededError):  # not an ExceptionGroup
        await harness.run(gw, uuid.uuid4(), FIXTURES)


@pytest.mark.anyio
async def test_the_run_stops_at_its_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    import anyio

    class Slow(FakeProvider):
        async def complete(self, call: ProviderCall) -> Any:
            await anyio.sleep(1)
            return await super().complete(call)

    monkeypatch.setattr(harness, "RUN_DEADLINE_SECONDS", 0.2)
    gw = Gateway(MODELS, Slow(responder=_yes), FakeSpendGuard())
    with pytest.raises(TimeoutError):
        await harness.run(gw, uuid.uuid4(), FIXTURES)


def test_the_run_deadline_is_inside_the_job_deadline() -> None:
    assert harness.RUN_DEADLINE_SECONDS < 20 * 60  # jobs.JOB_DEADLINE (core)
