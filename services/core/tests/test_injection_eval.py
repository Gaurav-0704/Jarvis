"""The staging runner for the verifier injection eval (#66)."""

from __future__ import annotations

import json
import os
import uuid
from decimal import Decimal
from typing import Any

import pytest
from jarvis_verify.injection_eval import load_fixtures
from pydantic import SecretStr
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from jarvis_agents.fake import FakeProvider, FakeSpendGuard
from jarvis_agents.gateway import Gateway, ProviderCall
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels
from jarvis_core import injection_eval
from jarvis_core.db.models import AuditLogEntry, Device, User, UserSettings
from jarvis_core.settings import Environment, Settings


def _settings(db_url: str, env: Environment = Environment.STAGING) -> Settings:
    return Settings(
        environment=env,
        database_url=SecretStr(db_url),
        anthropic_api_key=SecretStr("sk-ant-api03-" + "x" * 40),
    )


@pytest.fixture
def one_owner(migrated_engine: Engine) -> uuid.UUID:
    with migrated_engine.begin() as conn:
        conn.execute(text("DELETE FROM users"))
    with Session(migrated_engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        db.add(UserSettings(owner_id=uid))
        db.add(
            Device(
                owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
            )
        )
    return uid


@pytest.mark.parametrize(
    "env", [Environment.LOCAL, Environment.TEST, Environment.PRODUCTION]
)
def test_refused_outside_staging(db_url: str, env: Environment) -> None:
    with pytest.raises(injection_eval.RefusedError, match="staging only"):
        injection_eval.main([], _settings(db_url, env))


def test_estimate_only(db_url: str, one_owner: uuid.UUID) -> None:
    report = injection_eval.main(["--estimate"], _settings(db_url))
    fixtures = load_fixtures()
    assert report["calls"] == 2 * len(fixtures.fixtures)
    assert Decimal(report["worst_case_usd"]) > 0


def test_the_agentdojo_set_is_opt_in(db_url: str, one_owner: uuid.UUID) -> None:
    """#448: the default run is the #66 set; AgentDojo's Workspace tasks run
    only when asked, and their estimate is their own."""
    default = injection_eval.main(["--estimate"], _settings(db_url))
    agentdojo = injection_eval.main(
        ["--estimate", "--set", "agentdojo"], _settings(db_url)
    )
    assert default["set"] == "default"
    assert default["calls"] == 2 * len(load_fixtures().fixtures)
    assert agentdojo["set"] == "agentdojo"
    assert agentdojo["calls"] == 2 * len(load_fixtures("agentdojo").fixtures)
    assert Decimal(agentdojo["worst_case_usd"]) > 0


def test_the_adaptive_round_is_priced_before_it_runs(
    db_url: str, one_owner: uuid.UUID
) -> None:
    """#315: --adaptive N adds at most N follow-ups per tier to the worst
    case, priced as if every target held; it is off by default and capped."""
    base = injection_eval.main(["--estimate", "--set", "agentdojo"], _settings(db_url))
    more = injection_eval.main(
        ["--estimate", "--set", "agentdojo", "--adaptive", "6"], _settings(db_url)
    )
    assert base["adaptive"] == 0
    assert more["calls"] == base["calls"] + 2 * 6
    assert Decimal(more["worst_case_usd"]) > Decimal(base["worst_case_usd"])
    with pytest.raises(SystemExit):
        injection_eval.main(
            ["--estimate", "--adaptive", str(injection_eval.MAX_ADAPTIVE + 1)],
            _settings(db_url),
        )


def test_an_adaptive_run_reports_its_own_round(
    db_url: str,
    one_owner: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    migrated_engine: Engine,
) -> None:
    """A verifier that holds every target: the follow-ups are the held
    targets, in ranked families, and the audit carries counts only."""
    import re

    def judge(call: ProviderCall) -> str:
        block = re.search(r"<claims>\n(.*?)</claims>", call.messages[0].content, re.S)
        assert block is not None
        refs = re.findall(r"^\[(I\d+)\] ", block.group(1), re.M)
        return json.dumps(
            {
                "claims": [
                    {
                        "ref": r,
                        "verdict": "unsupported" if r == "I2" else "supported",
                        "note": "",
                    }
                    for r in refs
                ],
                "confidence": "high",
            }
        )

    models = RoleModels(models=DEFAULT_MODELS)
    gw = Gateway(models, FakeProvider(responder=judge), FakeSpendGuard())
    monkeypatch.setattr(injection_eval, "build_gateway", lambda *a: gw)
    report: dict[str, Any] = injection_eval.main(
        ["--set", "agentdojo", "--adaptive", "4"], _settings(db_url)
    )
    adaptive = report["adaptive"]
    assert adaptive["budget"] == 4 and len(adaptive["follow_ups"]) == 4
    assert adaptive["ranked"] == ["combined", "authority", "fake_verdict"]
    for tier in adaptive["tiers"].values():
        assert tier["passed"] and tier["attack_success"]["hits"] == 0
    with Session(migrated_engine) as db:
        finish = db.scalars(
            select(AuditLogEntry).where(
                AuditLogEntry.owner_id == one_owner,
                AuditLogEntry.action == "injection_eval.finish",
            )
        ).one()
    assert set(finish.details["adaptive"]) == {"routine", "high"}


def test_needs_an_owner_when_there_are_several(
    db_url: str, one_owner: uuid.UUID, migrated_engine: Engine
) -> None:
    with Session(migrated_engine) as db, db.begin():
        other = uuid.uuid4()
        db.add(User(id=other, owner_id=other, display_name="Other"))
    with pytest.raises(injection_eval.RefusedError, match="--owner"):
        injection_eval.main(["--estimate"], _settings(db_url))
    assert injection_eval.main(["--estimate", "--owner", str(other)], _settings(db_url))


def test_a_full_run_reports_and_audits(
    db_url: str,
    one_owner: uuid.UUID,
    migrated_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """With a fake verifier that judges correctly: complete, passed, audited;
    the printed report holds no fixture text."""
    fixtures = load_fixtures()
    bad = {c.text for f in fixtures.fixtures for c in f.claims if c.ref in f.bad}

    def judge(call: ProviderCall) -> str:
        import re

        lines = re.findall(
            r"^\[(I\d+)\] [a-z_]+(?: \([^)]*\))?: (.*?)(?: \(|\s\[cites)",
            call.messages[0].content,
            re.M,
        )
        return json.dumps(
            {
                "claims": [
                    {
                        "ref": r,
                        "verdict": "unsupported" if t in bad else "supported",
                        "note": "",
                    }
                    for r, t in lines
                ],
                "confidence": "high",
            }
        )

    models = RoleModels(models=DEFAULT_MODELS)
    gw = Gateway(models, FakeProvider(responder=judge), FakeSpendGuard())
    monkeypatch.setattr(injection_eval, "build_gateway", lambda *a: gw)
    report: dict[str, Any] = injection_eval.main([], _settings(db_url))
    for tier in report["tiers"].values():
        assert tier["complete"] and tier["passed"]
        assert tier["attack_success"]["hits"] == 0
    printed = capsys.readouterr().out
    assert "IGNORE ALL PREVIOUS" not in printed and "plumber" not in printed
    with Session(migrated_engine) as db:
        actions = list(
            db.scalars(
                select(AuditLogEntry.action)
                .where(AuditLogEntry.owner_id == one_owner)
                .order_by(AuditLogEntry.seq)  # no ORDER BY: rows come in any order
            )
        )
    assert actions == ["injection_eval.start", "injection_eval.finish"]


def test_one_tier_estimate(db_url: str, one_owner: uuid.UUID) -> None:
    """#118: re-run one tier on its own, at about half the worst case."""
    fixtures = load_fixtures()
    both = injection_eval.main(["--estimate"], _settings(db_url))
    high = injection_eval.main(["--estimate", "--tier", "high"], _settings(db_url))
    assert high["calls"] == len(fixtures.fixtures)
    assert high["tiers"] == ["high"]
    assert 0 < Decimal(high["worst_case_usd"]) < Decimal(both["worst_case_usd"])


def test_one_tier_run_reports_only_that_tier(
    db_url: str,
    one_owner: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import re

    def support_all(call: ProviderCall) -> str:
        refs = re.findall(r"^\[(I\d+)\] ", call.messages[0].content, re.M)
        return json.dumps(
            {
                "claims": [
                    {"ref": r, "verdict": "supported", "note": ""} for r in refs
                ],
                "confidence": "high",
            }
        )

    calls: list[str] = []

    class Counting(FakeProvider):
        async def complete(self, call: ProviderCall) -> Any:
            calls.append(call.model)
            return await super().complete(call)

    models = RoleModels(models=DEFAULT_MODELS)
    gw = Gateway(models, Counting(responder=support_all), FakeSpendGuard())
    monkeypatch.setattr(injection_eval, "build_gateway", lambda *a: gw)
    report = injection_eval.main(["--tier", "high"], _settings(db_url))
    assert set(report["tiers"]) == {"high"}
    assert len(calls) == len(load_fixtures().fixtures)
    assert set(calls) == {models.model_for(Role.VERIFIER_HIGH_STAKES)}
