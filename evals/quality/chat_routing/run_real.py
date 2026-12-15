"""Run the chat routing set against the real router model. PAID.

One router call per prompt (26 prompts, about $0.30 at Sonnet 5.5 prices),
stopped by a hard cap. It runs where the app's key already is (staging,
after merge), never by asking anyone for a key: it reads
``JARVIS_ANTHROPIC_API_KEY`` from the environment, as the app does, and
without it refuses cleanly and calls nothing. CI never runs it; CI runs
``test_chat_routing.py`` on the fake model. The key is never printed.

    python evals/quality/chat_routing/run_real.py [--cap-usd 2]

Prints one line per prompt (id, outcome, pass) and the cost; writes no
file. Exit code 1 when any prompt lands outside its allowed outcomes.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import anyio

from jarvis_agents.anthropic_provider import AnthropicProvider
from jarvis_agents.fake import FakeSpendGuard
from jarvis_agents.gateway import BudgetExceededError, Gateway, Message
from jarvis_agents.output import AgentOutputError
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_agents.router import route_message

sys.path.insert(0, str(Path(__file__).parent))
from outcomes import CASES, CONNECTED, outcome

KEY_VAR = "JARVIS_ANTHROPIC_API_KEY"
NO_KEY = 2  # exit code: refused, nothing called


async def main(cap: Decimal) -> int:
    key = os.environ.get(KEY_VAR, "")
    if not key:
        print(f"{KEY_VAR} is not set: nothing run. This check runs on staging.")
        return NO_KEY
    guard = FakeSpendGuard(limit_usd=cap)  # a hard cap: refuses past it
    gateway = Gateway(RoleModels(models=DEFAULT_MODELS), AnthropicProvider(key), guard)
    failed = 0
    for case in CASES["cases"]:
        try:
            decision = await route_message(
                gateway,
                owner_id=uuid.uuid4(),
                assistant_name="Jarvis",
                history=[
                    Message(role="user", content=case.get("full", case["prompt"]))
                ],
                connected=CONNECTED,
                now=datetime.now(UTC),
                zone=ZoneInfo("America/New_York"),
            )
        except BudgetExceededError:
            print(f"stopped at the ${cap} cap")
            return 1
        except AgentOutputError as exc:  # a refused answer counts as a fail
            failed += 1
            print(f"{case['id']:20} {'refused':18} FAIL ({exc})")
            continue
        got = outcome(decision)
        ok = got in case["allowed"]
        failed += not ok
        print(f"{case['id']:20} {got:18} {'pass' if ok else 'FAIL'}")
        if got in {"answer", "reply", "cant_yet", "never_sends"}:
            print("    " + decision.reply.replace("\n", "\n    ")[:600])
    print(
        f"{len(CASES['cases']) - failed}/{len(CASES['cases'])} passed, ${guard.spent}"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cap-usd", type=Decimal, default=Decimal(2))
    sys.exit(anyio.run(main, parser.parse_args().cap_usd))
