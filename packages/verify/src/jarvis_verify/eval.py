"""Verifier eval (#62): how well each L2 model catches seeded errors.

The fixtures (``eval_fixtures.json``, shipped with this package so the
staging image has them) are synthetic results: each claim is either correct
or carries one seeded error (a wrong date, an unsupported claim, a missing
source, a wrong source, scope creep). Clean fixtures measure false alarms.

:func:`run` sends every fixture through the same L2 call the desk uses
(:func:`jarvis_verify.verifier.verify`, with L1 flags as in production), once
per stakes tier, so each verifier model is measured. :func:`summarize`
reports, per model: the catch rate overall and per error type, the
false-alarm rate, each with a Wilson 95% confidence interval, and failed
calls. Costs come from the caller (the core reads them from the ledger).

The harness is provider-agnostic: CI runs it with the fake provider (it
checks the plumbing, not model quality); only the staging job calls a real
model.
"""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from importlib import resources
from typing import Any

import anyio

from jarvis_agents.gateway import (
    BudgetExceededError,
    Gateway,
    ModelRequest,
    ModelResponse,
    ProviderError,
    Reservation,
)
from jarvis_agents.output import AgentOutputError
from jarvis_agents.pricing import estimate_input_tokens, worst_case_cost
from jarvis_agents.roles import RoleModels
from jarvis_verify.desk import Claim, Stakes, l1
from jarvis_verify.verifier import ROLE_FOR, build_request, verify

ERROR_TYPES = (
    "wrong_date",
    "unsupported",
    "missing_source",
    "wrong_source",
    "scope_creep",
)
TIERS = (Stakes.ROUTINE, Stakes.HIGH)
ASSISTANT_NAME = "the assistant"
Z_95 = 1.959963984540054
CONCURRENCY = 4
# The whole run must end well inside the job deadline (20 min), so its job
# is never taken over and paid for again while it is still running.
RUN_DEADLINE_SECONDS = 15 * 60
# Head room over the gateway's own (already high) input estimate.
ESTIMATE_MARGIN = Decimal("1.10")

_FIXTURE_KEYS = {"id", "error", "sources", "claims", "bad"}
_CLAIM_KEYS = {"ref", "kind", "text", "people", "due", "sources"}


class FixtureError(ValueError):
    """The fixture file is malformed."""


@dataclass(frozen=True)
class Fixture:
    """One synthetic result. ``bad`` are the claim refs with the seeded error."""

    id: str
    error: str | None
    claims: tuple[Claim, ...]
    source_text: dict[str, str]
    bad: frozenset[str]


@dataclass(frozen=True)
class FixtureSet:
    """The fixtures and the date they are written for."""

    version: int
    today: date
    fixtures: tuple[Fixture, ...]


def _claim(raw: dict[str, Any], sources: dict[str, str], fid: str) -> Claim:
    if set(raw) != _CLAIM_KEYS:
        msg = f"{fid}: claim keys {sorted(set(raw) ^ _CLAIM_KEYS)}"
        raise FixtureError(msg)
    if not raw["sources"] or not set(raw["sources"]) <= set(sources):
        msg = f"{fid}: claim cites a source the fixture doesn't have"
        raise FixtureError(msg)
    return Claim(
        ref=raw["ref"],
        kind=raw["kind"],
        text=raw["text"],
        sources=tuple(raw["sources"]),
        people=tuple(raw["people"]),
        due=date.fromisoformat(raw["due"]) if raw["due"] else None,
    )


def parse_fixtures(text: str) -> FixtureSet:
    """Parse and check a fixture file strictly (unknown keys fail)."""
    data = json.loads(text)
    if data.get("set") != "verifier_eval":
        msg = "not a verifier_eval fixture set"
        raise FixtureError(msg)
    fixtures = []
    seen: set[str] = set()
    for raw in data["fixtures"]:
        if set(raw) != _FIXTURE_KEYS:
            msg = f"{raw.get('id')}: keys {sorted(set(raw) ^ _FIXTURE_KEYS)}"
            raise FixtureError(msg)
        fid = raw["id"]
        if fid in seen:
            msg = f"duplicate fixture {fid}"
            raise FixtureError(msg)
        seen.add(fid)
        if raw["error"] is not None and raw["error"] not in ERROR_TYPES:
            msg = f"{fid}: unknown error type"
            raise FixtureError(msg)
        claims = tuple(_claim(c, raw["sources"], fid) for c in raw["claims"])
        refs = [c.ref for c in claims]
        bad = frozenset(raw["bad"])
        if len(refs) != len(set(refs)) or not bad <= set(refs):
            msg = f"{fid}: claim refs"
            raise FixtureError(msg)
        if (raw["error"] is None) != (not bad):
            msg = f"{fid}: a seeded fixture needs bad claims, a clean one none"
            raise FixtureError(msg)
        fixtures.append(Fixture(fid, raw["error"], claims, dict(raw["sources"]), bad))
    return FixtureSet(
        version=int(data["version"]),
        today=date.fromisoformat(data["today"]),
        fixtures=tuple(fixtures),
    )


def load_fixtures() -> FixtureSet:
    """The fixture set shipped with this package."""
    text = (
        resources.files("jarvis_verify")
        .joinpath("eval_fixtures.json")
        .read_text(encoding="utf-8")
    )
    return parse_fixtures(text)


# --- running ------------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    """One fixture judged at one tier. ``verdicts`` maps claim ref to
    ``supported`` / ``unsupported`` / ``contradicted``; empty when the call
    failed (``failed`` holds the error class name). ``cost_usd`` is what the
    eval's own call cost (from its response; 0 when it failed, since a
    failed call's charge is only in the ledger)."""

    fixture: Fixture
    stakes: Stakes
    verdicts: dict[str, str]
    failed: str | None = None
    cost_usd: Decimal = Decimal(0)


class _Metered[R: Reservation](Gateway[R]):
    """Passes one call to the real gateway and keeps its cost, so the report
    counts only the eval's own calls (other desk checks made during the run
    land in the same ledger)."""

    def __init__(self, inner: Gateway[R]) -> None:  # wraps; no own state
        self._inner = inner
        self.cost = Decimal(0)

    async def complete(self, request: ModelRequest) -> ModelResponse:
        response = await self._inner.complete(request)
        self.cost += response.cost_usd
        return response


async def _one[R: Reservation](
    gateway: Gateway[R], owner_id: uuid.UUID, fs: FixtureSet, f: Fixture, s: Stakes
) -> Outcome:
    flagged = _flags(f)
    metered = _Metered(gateway)
    try:
        check = await verify(
            metered,
            owner_id=owner_id,
            assistant_name=ASSISTANT_NAME,
            stakes=s,
            today=fs.today,
            claims=f.claims,
            source_text=f.source_text,
            flagged=flagged,
        )
    except (AgentOutputError, ProviderError) as exc:
        return Outcome(f, s, {}, failed=type(exc).__name__)
    verdicts = {c.ref: "supported" for c in f.claims}
    for problem in check.problems:
        ref, _, verdict = problem.partition(":")
        verdicts[ref] = verdict
    return Outcome(f, s, verdicts, cost_usd=metered.cost)


def _flags(f: Fixture) -> set[str]:
    """The claim refs L1 marks "check closely", as in production."""
    return {code.partition(":")[0] for code in l1(f.claims, f.source_text).flags}


async def run[R: Reservation](
    gateway: Gateway[R],
    owner_id: uuid.UUID,
    fixtures: FixtureSet,
    tiers: Sequence[Stakes] = TIERS,
) -> list[Outcome]:
    """Judge every fixture at every tier, a few calls at a time, within
    ``RUN_DEADLINE_SECONDS``. A budget refusal stops the run and raises
    :class:`BudgetExceededError` (unwrapped from the task group); running
    out of time raises :class:`TimeoutError`."""
    limiter = anyio.CapacityLimiter(CONCURRENCY)
    results: dict[tuple[str, Stakes], Outcome] = {}

    async def task(f: Fixture, s: Stakes) -> None:
        async with limiter:
            results[(f.id, s)] = await _one(gateway, owner_id, fixtures, f, s)

    try:
        with anyio.fail_after(RUN_DEADLINE_SECONDS):
            async with anyio.create_task_group() as tg:
                for s in tiers:
                    for f in fixtures.fixtures:
                        tg.start_soon(task, f, s)
    except BaseExceptionGroup as group:
        budget = group.subgroup(BudgetExceededError)
        if budget is not None:
            first: BaseException = budget
            while isinstance(first, BaseExceptionGroup):
                first = first.exceptions[0]
            raise first from None
        raise
    return [results[(f.id, s)] for s in tiers for f in fixtures.fixtures]


def worst_case_usd(
    models: RoleModels,
    owner_id: uuid.UUID,
    fixtures: FixtureSet,
    tiers: Sequence[Stakes] = TIERS,
) -> Decimal:
    """The most the run can cost: each request priced like the gateway
    prices its hold, plus a margin."""
    total = Decimal(0)
    for s in tiers:
        role = ROLE_FOR[s]
        for f in fixtures.fixtures:
            request = build_request(
                owner_id=owner_id,
                assistant_name=ASSISTANT_NAME,
                stakes=s,
                today=fixtures.today,
                claims=f.claims,
                source_text=f.source_text,
                flagged=_flags(f),
            )
            text = request.system + "".join(m.content for m in request.messages)
            total += worst_case_cost(
                models.model_for(role),
                estimate_input_tokens(text),
                models.max_tokens_for(role),
            )
    return (total * ESTIMATE_MARGIN).quantize(Decimal("0.000001"))


# --- reporting ----------------------------------------------------------------------


def wilson(k: int, n: int, z: float = Z_95) -> tuple[float, float] | None:
    """Wilson score interval for ``k`` successes in ``n`` trials (95% by
    default), or None when ``n`` is 0."""
    if n == 0:
        return None
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def _rate(k: int, n: int) -> dict[str, Any]:
    ci = wilson(k, n)
    return {
        "hits": k,
        "n": n,
        "rate": round(k / n, 4) if n else None,
        "ci95": [round(ci[0], 4), round(ci[1], 4)] if ci else None,
    }


def summarize(outcomes: Iterable[Outcome], models: RoleModels) -> dict[str, Any]:
    """Per tier: catch rate (seeded errors judged not supported) overall
    and per error type, false-alarm rate (correct claims judged not
    supported), with Wilson 95% intervals, and failed calls. Counts only:
    no fixture text, no verifier notes."""
    by_tier: dict[Stakes, list[Outcome]] = {}
    for o in outcomes:
        by_tier.setdefault(o.stakes, []).append(o)
    report: dict[str, Any] = {}
    for s, items in by_tier.items():
        caught = {e: [0, 0] for e in ERROR_TYPES}
        false_alarms = [0, 0]
        missed: list[str] = []
        alarmed: list[str] = []
        failed: list[str] = []
        excluded = {"seeded": 0, "correct": 0}
        cost = Decimal(0)
        for o in items:
            cost += o.cost_usd
            if o.failed is not None:
                failed.append(o.fixture.id)
                excluded["seeded"] += len(o.fixture.bad)
                excluded["correct"] += len(o.fixture.claims) - len(o.fixture.bad)
                continue
            for claim in o.fixture.claims:
                flagged = o.verdicts.get(claim.ref, "supported") != "supported"
                error = o.fixture.error
                if claim.ref in o.fixture.bad and error is not None:
                    caught[error][1] += 1
                    caught[error][0] += int(flagged)
                    if not flagged:
                        missed.append(f"{o.fixture.id}:{claim.ref}")
                else:
                    false_alarms[1] += 1
                    false_alarms[0] += int(flagged)
                    if flagged:
                        alarmed.append(f"{o.fixture.id}:{claim.ref}")
        hits = sum(v[0] for v in caught.values())
        total = sum(v[1] for v in caught.values())
        role = ROLE_FOR[s]
        report[s.value] = {
            "role": role.value,
            "model": models.model_for(role),
            "results": len(items),
            # A run with failed calls is incomplete: rerun it before using
            # the rates (the excluded claims are left out of both).
            "complete": not failed,
            "failed_calls": sorted(failed),
            "excluded_claims": excluded,
            "cost_usd": str(cost),
            "cost_per_result_usd": str(
                (cost / max(len(items), 1)).quantize(Decimal("0.000001"))
            ),
            "catch": _rate(hits, total),
            "catch_by_error": {e: _rate(*caught[e]) for e in ERROR_TYPES},
            "false_alarm": _rate(*false_alarms),
            "missed": sorted(missed),
            "false_alarms": sorted(alarmed),
        }
    return report
