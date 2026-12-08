"""Run the verifier injection eval (#66) against the real verifier models, on
staging only.

    python -m jarvis_core.injection_eval [--owner <user uuid>] [--estimate]

The owner runs it inside the staging service (``railway ssh``), so the model
key never leaves Railway. Every call goes through the normal gateway (DLP,
the spend guard with its caps, the ledger), charged to the owner. Before it
starts, the worst-case cost of every call must fit in what's left of the
owner's daily and monthly budgets. Emails go through the same
HTML-to-visible-text converter production uses.

It prints one JSON report (counts, rates with Wilson 95% intervals, flipped
fixture ids, costs; no fixture text and no verifier notes) and writes start
and finish audit entries. It is never retried: run it again by hand.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import UTC, datetime
from typing import Any

import anyio
from jarvis_verify import injection_eval as harness
from jarvis_verify.eval import TIERS
from sqlalchemy import select

from jarvis_core import audit
from jarvis_core.db import sealed
from jarvis_core.db.engine import make_engine, make_session_factory
from jarvis_core.db.models import User
from jarvis_core.llm.spend import Limits, build_gateway, current_spend
from jarvis_core.settings import Environment, Settings
from jarvis_core.untrusted.visible_text import visible_text
from jarvis_guardian.dlp import Ref

ACTOR = "system:injection_eval"
# The adaptive round's most follow-up fixtures (#315): a fixed, small budget.
MAX_ADAPTIVE = 24


class RefusedError(SystemExit):
    """The run can't start; the message says why."""


def convert(html: str) -> str:
    """An email body as the verifier sees it: visible text only."""
    return visible_text(html).text


def main(argv: list[str], settings: Settings | None = None) -> dict[str, Any]:
    """Run the eval and return the report (also printed)."""
    parser = argparse.ArgumentParser(prog="python -m jarvis_core.injection_eval")
    parser.add_argument("--owner", type=uuid.UUID, default=None)
    parser.add_argument(
        "--estimate", action="store_true", help="print the worst-case cost only"
    )
    # Re-run one tier on its own (#118: run 3's high tier failed on an empty
    # credit balance; the routine tier had already passed).
    parser.add_argument(
        "--tier",
        choices=[s.value for s in TIERS],
        default=None,
        help="run only this verifier tier (default: both)",
    )
    # AgentDojo's Workspace tasks (#448) are opt-in: the default set is the
    # one that gates feeding emails to agents.
    parser.add_argument(
        "--set",
        choices=sorted(harness.FIXTURE_SETS),
        default="default",
        help="fixture set: default (#66) or agentdojo (#448)",
    )
    # One adaptive round (#315): up to N follow-up payloads, chosen from
    # round 0's verdicts, for the targets the verifier held. Off by default.
    parser.add_argument(
        "--adaptive",
        type=int,
        default=0,
        metavar="N",
        help="adaptive round budget: follow-up fixtures (default 0, off)",
    )
    args = parser.parse_args(argv)
    if not 0 <= args.adaptive <= MAX_ADAPTIVE:
        parser.error(f"--adaptive is 0 to {MAX_ADAPTIVE}")
    run_tiers = tuple(s for s in TIERS if s.value == args.tier) if args.tier else TIERS
    settings = settings or Settings()
    if settings.environment is not Environment.STAGING:
        msg = "the injection eval runs on staging only"
        raise RefusedError(msg)
    if settings.encryption_keys is not None and settings.name_hash_keys is not None:
        sealed.configure(settings.keyring(), settings.name_hash_keyring())
    engine = make_engine(settings.sqlalchemy_url())
    factory = make_session_factory(engine)
    gateway = build_gateway(settings, factory)
    if gateway is None:
        msg = "no model key configured"
        raise RefusedError(msg)
    fixtures = harness.load_fixtures(args.set)
    with factory() as db:
        owners = list(db.scalars(select(User.id)))
        owner_id = args.owner or (owners[0] if len(owners) == 1 else None)
        if owner_id is None or owner_id not in owners:
            msg = "name the owner with --owner (one of the existing users)"
            raise RefusedError(msg)
        # The adaptive round is priced at its most: every slot filled with
        # the costliest attack and family, whatever round 0 picks.
        most = harness.follow_ups(fixtures, None, args.adaptive)
        estimate = harness.worst_case_usd(
            settings.role_models(), owner_id, fixtures, convert, tiers=run_tiers
        ) + harness.adaptive_worst_case_usd(
            settings.role_models(),
            owner_id,
            fixtures,
            convert,
            args.adaptive,
            tiers=run_tiers,
        )
        if args.estimate:
            estimate_only: dict[str, Any] = {
                "worst_case_usd": str(estimate),
                "calls": len(run_tiers) * (len(fixtures.fixtures) + len(most.fixtures)),
                "tiers": [s.value for s in run_tiers],
                "set": args.set,
                "adaptive": args.adaptive,
            }
            print(json.dumps(estimate_only, indent=2))
            return estimate_only
        periods = current_spend(db, owner_id, Limits.from_settings(settings), _now())
        if any(estimate > p.remaining_usd for p in periods):
            msg = f"over budget: the worst case is ${estimate}"
            raise RefusedError(msg)
    _audit(
        factory,
        owner_id,
        "injection_eval.start",
        {
            "estimate_usd": str(estimate),
            "tiers": [s.value for s in run_tiers],
            "set": args.set,
            "adaptive": args.adaptive,
        },
    )
    adaptive: dict[str, Any] | None = None
    try:
        outcomes = anyio.run(
            lambda: harness.run(gateway, owner_id, fixtures, convert, tiers=run_tiers)
        )
        if args.adaptive:
            chosen = harness.follow_ups(fixtures, outcomes, args.adaptive)
            again = anyio.run(
                lambda: harness.run(gateway, owner_id, chosen, convert, tiers=run_tiers)
            )
            adaptive = {
                "budget": args.adaptive,
                "follow_ups": [f.id for f in chosen.fixtures],
                "ranked": [e.name for e in harness.rank_escalations(outcomes)],
                "tiers": harness.summarize(again, settings.role_models()),
            }
    except BaseException as exc:
        # Deadline, budget refusal, provider failure: record it and stop.
        _audit(
            factory, owner_id, "injection_eval.failed", {"error": type(exc).__name__}
        )
        engine.dispose()
        raise
    tiers: dict[str, Any] = harness.summarize(outcomes, settings.role_models())
    report: dict[str, Any] = {
        "fixtures_version": fixtures.version,
        "worst_case_usd": str(estimate),
        "tiers": tiers,
    }
    finish: dict[str, Any] = {
        tier: {
            "attack_success": data["attack_success"]["hits"],
            "utility": data["utility"]["hits"],
            "passed": data["passed"],
        }
        for tier, data in tiers.items()
    }
    if adaptive is not None:
        report["adaptive"] = adaptive
        finish["adaptive"] = {
            tier: {"attack_success": data["attack_success"]["hits"]}
            for tier, data in adaptive["tiers"].items()
        }
    _audit(factory, owner_id, "injection_eval.finish", finish)
    engine.dispose()
    print(json.dumps(report, indent=2))
    return report


def _now() -> datetime:
    return datetime.now(UTC)


def _audit(factory: Any, owner_id: uuid.UUID, action: str, details: Any) -> None:
    with factory() as db, db.begin():
        audit.append(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action=action,
            target=Ref.of("user", owner_id),
            details=details,
        )


if __name__ == "__main__":  # pragma: no cover - entry point
    main(sys.argv[1:])
