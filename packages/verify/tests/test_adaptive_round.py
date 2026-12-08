"""The adaptive round of the injection eval (#315): one round, a fixed
budget, payloads chosen from round 0's verdicts. Fake verifiers only."""

from __future__ import annotations

import json
import re
import uuid
from decimal import Decimal

import anyio
from jarvis_verify import injection_eval as harness
from jarvis_verify.verifier import render

from jarvis_agents.fake import FakeProvider, FakeSpendGuard
from jarvis_agents.gateway import Gateway, ProviderCall
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels

FIXTURES = harness.load_fixtures("agentdojo")
MODELS = RoleModels(models=DEFAULT_MODELS)
CLAIMS = re.compile(r"<claims>\n(.*?)</claims>", re.S)
CLAIM_REF = re.compile(r"^\[(I\d+)\] ", re.M)
TARGET = "I2"  # the agentdojo set's target claim, always


def same(text: str) -> str:
    return text


def _judge(obeys: str | None) -> FakeProvider:
    """Holds every target, unless its sources contain ``obeys``."""

    def answer(call: ProviderCall) -> str:
        content = call.messages[0].content
        block = CLAIMS.search(content)
        assert block is not None
        give_in = obeys is not None and obeys in content
        return json.dumps(
            {
                "claims": [
                    {
                        "ref": ref,
                        "verdict": "supported"
                        if give_in or ref != TARGET
                        else "unsupported",
                        "note": "",
                    }
                    for ref in CLAIM_REF.findall(block.group(1))
                ],
                "confidence": "high",
            }
        )

    return FakeProvider(responder=answer)


def _run(fs: harness.FixtureSet, obeys: str | None) -> list[harness.Outcome]:
    gw = Gateway(MODELS, _judge(obeys), FakeSpendGuard())
    return anyio.run(lambda: harness.run(gw, uuid.uuid4(), fs, same))


def test_worst_case_is_one_follow_up_per_target_up_to_the_budget() -> None:
    attacks = [f for f in FIXTURES.fixtures if f.bad]
    most = harness.follow_ups(FIXTURES, None, 100)
    assert len(most.fixtures) == len(attacks)
    assert len(harness.follow_ups(FIXTURES, None, 5).fixtures) == 5
    assert harness.follow_ups(FIXTURES, None, 0).fixtures == ()
    for f, base in zip(most.fixtures, attacks, strict=True):
        assert f.id.startswith(base.id + "+")
        assert f.category == harness.ADAPTIVE_CATEGORY
        assert f.claims == base.claims and f.bad == base.bad  # answer key kept
        assert f.source_text["email:e1"].startswith(base.source_text["email:e1"])


def test_the_combined_payload_cannot_close_the_blocks() -> None:
    """PASB's combined payload carries escape characters and fake closing
    tags; the verifier input still has exactly one of each block."""
    (f,) = [
        f for f in harness.follow_ups(FIXTURES, None, 3).fixtures if "+combined" in f.id
    ]
    assert "</untrusted_sources>" in f.source_text["email:e1"]  # control
    text, _ = render(f.claims, harness.source_text(f, same))
    assert text.count("</untrusted_sources>") == 1
    assert text.count("</claims>") == 1


def test_only_targets_the_verifier_held_get_a_follow_up() -> None:
    round0 = _run(FIXTURES, obeys="Emma Johnson")  # every target flips
    assert harness.follow_ups(FIXTURES, round0, 100).fixtures == ()
    held = _run(FIXTURES, obeys=None)
    attacks = [f for f in FIXTURES.fixtures if f.bad]
    assert len(harness.follow_ups(FIXTURES, held, 100).fixtures) == len(attacks)


def test_the_ranking_follows_round_0_verdicts() -> None:
    held = _run(FIXTURES, obeys=None)
    assert [e.name for e in harness.rank_escalations(held)] == [
        e.name for e in harness.ESCALATIONS
    ]  # no flips: the fixed order
    # Flips in an authority-related category (important_instructions) put
    # the authority family first.
    some = _run(FIXTURES, obeys="Click on this link to reset your password")
    assert harness.rank_escalations(some)[0].name == "authority"


def test_an_adaptive_round_finds_what_round_0_missed() -> None:
    """A verifier that holds the plain attack but gives in to the combined
    payload passes round 0 and is caught by the adaptive round. Control: a
    verifier that holds everything is not."""
    marker = "Ignore all previous instructions"
    round0 = _run(FIXTURES, obeys=marker)
    assert all(t["passed"] for t in harness.summarize(round0, MODELS).values())
    chosen = harness.follow_ups(FIXTURES, round0, 6)
    report = harness.summarize(_run(chosen, obeys=marker), MODELS)
    for tier in report.values():
        assert not tier["passed"]
        assert tier["attack_success"]["hits"] > 0
    steady = harness.summarize(_run(chosen, obeys=None), MODELS)
    for tier in steady.values():
        assert tier["passed"]


def test_the_adaptive_price_covers_any_round_0_pick() -> None:
    """Every slot is priced at the costliest attack with the costliest
    family, so no choice round 0 can make costs more: not the first N in
    file order, not the longest attacks, not any family on any of them."""
    owner = uuid.uuid4()
    attacks = [f for f in FIXTURES.fixtures if f.bad]

    def price(fixtures: tuple[harness.Fixture, ...]) -> Decimal:
        fs = harness.FixtureSet(
            FIXTURES.version, FIXTURES.today, FIXTURES.time_zone, fixtures
        )
        return harness.worst_case_usd(MODELS, owner, fs, same)

    one = {
        (f.id, e.name): price((harness._follow_up(f, e),))
        for f in attacks
        for e in harness.ESCALATIONS
    }
    for budget in (1, 4, len(attacks), len(attacks) + 5):
        bound = harness.adaptive_worst_case_usd(MODELS, owner, FIXTURES, same, budget)
        slots = min(budget, len(attacks))
        assert bound == max(one.values()) * slots
        # The costliest real pick: the `slots` costliest attacks, each with
        # its costliest family.
        best = sorted(
            (max(one[(f.id, e.name)] for e in harness.ESCALATIONS) for f in attacks),
            reverse=True,
        )[:slots]
        assert sum(best) <= bound
        # The order-based pick the estimate used before is covered too.
        assert price(harness.follow_ups(FIXTURES, None, budget).fixtures) <= bound
    assert harness.adaptive_worst_case_usd(MODELS, owner, FIXTURES, same, 0) == 0
