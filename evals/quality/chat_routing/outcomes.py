"""How a router decision reads to the owner, for the chat routing set."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jarvis_agents.router import NEVER_SENDS, NO_MONEY, Route, RouterDecision

CASES: dict[str, Any] = json.loads(
    (Path(__file__).parent / "cases.json").read_text(encoding="utf-8")
)
CONNECTED = frozenset(CASES["connected"])
_NEVER = NEVER_SENDS.split("{what}")[0]


def outcome(decision: RouterDecision) -> str:
    """One of: answer, reply, cant_yet, never_sends, refused_money,
    task:<ceo>."""
    if decision.route is not Route.REPLY:
        ceo = decision.route.ceo
        return f"task:{ceo.value if ceo else decision.route.value}"
    if decision.general:
        return "answer"
    if decision.reply == NO_MONEY:
        return "refused_money"
    if decision.needs:
        return "never_sends" if decision.reply.startswith(_NEVER) else "cant_yet"
    return "reply"
