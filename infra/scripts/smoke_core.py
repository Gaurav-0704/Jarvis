"""Run the real core with a scripted fake model, for the local smoke test only.

    JARVIS_ENVIRONMENT=local JARVIS_DATABASE_URL=... JARVIS_ENCRYPTION_KEYS=... \\
        JARVIS_NAME_HASH_KEYS=... JARVIS_BOOTSTRAP_TOKEN=... JARVIS_RUN_JOBS=true \\
        python infra/scripts/smoke_core.py [port]

The Phase 2 gate needs a full turn through all four roles without the real
API (CI and smoke never call it). The app has no fake-model mode, by design,
so this script builds the normal app from the environment and swaps its
model gateway for one with the fake provider and the real spend guard.
Everything else (routes, auth, DLP, scope guard, verification, jobs) is the
shipped code. It refuses to run unless the environment is ``local``, and it
is not part of the image.

The fake model answers each agent step by its response schema, like a
cooperative model would: the router hands requests mentioning a promise to
the Personal CEO, Life Admin suggests the commitment, the verifier supports
it, the CEO accepts it, and the brief picks the first checklist line. A
request about pricing goes to the Business CEO, whose Strategy & Research
department returns one finding and two options; "Ask the board" in that
task gets three members who all pick the first option; a request to draft
a launch post gets one draft from Marketing & Content (Phase 5).
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import uvicorn

from jarvis_agents.fake import FakeProvider, StepScript
from jarvis_agents.gateway import Gateway, ProviderCall
from jarvis_core.app import create_app
from jarvis_core.llm.spend import make_spend_guard
from jarvis_core.settings import Environment, Settings

OWNER_REF = re.compile(r"\[(S\d+)\] owner:")
CHECKLIST_REF = re.compile(r"\[(C\d+)\]")
CLAIM_REF = re.compile(r"^\[(I\d+)\]", re.M)
ZONE = ZoneInfo("America/New_York")  # the owner default


def answer(call: ProviderCall) -> str:
    """A cooperative answer for whichever agent step ``call`` is."""
    step = StepScript.step_of(call)
    text = call.messages[-1].content if call.messages else ""
    if step == "router":
        if "Draft a launch post" in text:  # Marketing & Content (Phase 5, #138)
            return json.dumps(
                {
                    "route": "business_ceo",
                    "reply": "",
                    "task_title": "Launch post",
                    "scope": "Draft a launch post from the owner's notes.",
                    "kinds": ["draft"],
                    "people": [],
                }
            )
        if "the app itself" in text:  # Engineering (Phase 7, #209)
            return json.dumps(
                {
                    "route": "engineering",
                    "reply": "",
                    "task_title": "Due date fix",
                    "scope": "Fix the reminders screen losing the due date.",
                    "kinds": ["engineering_item"],
                    "people": [],
                }
            )
        if "pricing" in text:  # a business request (Phase 5, #132)
            return json.dumps(
                {
                    "route": "business_ceo",
                    "reply": "",
                    "task_title": "Pricing options",
                    "scope": "Lay out the owner's pricing options from their notes.",
                    "kinds": ["finding", "option"],
                    "people": [],
                }
            )
        if "promised" in text:
            return json.dumps(
                {
                    "route": "personal_ceo",
                    "reply": "I'll note that promise.",
                    "task_title": "A promise to keep",
                    "scope": "Note the promise and the reminder the owner asked for.",
                    "kinds": ["commitment", "reminder"],
                    "people": ["Sam", "Niha"],
                }
            )
        return json.dumps(
            {
                "route": "reply",
                "reply": "Hello.",
                "task_title": "",
                "scope": "",
                "kinds": [],
                "people": [],
            }
        )
    if step == "plan":
        return json.dumps(
            {
                "cost": "free",
                "department": "life_admin",
                "brief": "Record the promise as a commitment, due today.",
                "reply": "Asking Life Admin.",
            }
        )
    if step == "work":
        today = datetime.now(ZONE).date().isoformat()
        return json.dumps(
            {
                "summary": "One commitment and one reminder.",
                "items": [
                    {
                        "kind": "commitment",
                        "text": "Return the drill",
                        "due": today,
                        "who": "Sam",
                        "direction": "by_me",
                        "sources": OWNER_REF.findall(call.messages[0].content)[:1],
                    },
                    {  # a reminder naming a person (#74)
                        "kind": "reminder",
                        "text": "Call about the project",
                        "due": today,
                        "who": "Niha",
                        "direction": "none",
                        "sources": OWNER_REF.findall(call.messages[0].content)[:1],
                    },
                ],
                "questions": [],
            }
        )
    if step == "verify":
        refs = dict.fromkeys(CLAIM_REF.findall(call.messages[0].content))
        return json.dumps(
            {
                "claims": [
                    {"ref": r, "verdict": "supported", "note": ""} for r in refs
                ],
                "confidence": "high",
            }
        )
    if step == "business_plan" and "Draft a launch post" in text:
        return json.dumps(
            {
                "cost": "free",
                "department": "marketing_content",
                "brief": "Draft one launch post from the notes.",
                "reply": "Asking Marketing & Content.",
            }
        )
    if step == "content":
        cited = OWNER_REF.findall(call.messages[0].content)[:1]
        return json.dumps(
            {
                "summary": "One post.",
                "drafts": [
                    {
                        "kind": "post",
                        "title": "Launch post",
                        "audience": "founders",
                        "channel": "LinkedIn",
                        "cost": {"level": "free", "text": "", "sources": []},
                        "body": "Churn was 4% last quarter. Talk to us!",
                        "facts": [
                            {"text": "Churn was 4% last quarter.", "sources": cited}
                        ],
                    }
                ],
                "questions": [],
            }
        )
    if step == "board":
        return json.dumps(
            {
                "pick": "Raise prices",
                "points": [
                    {
                        "option": "Raise prices",
                        "stance": "for",
                        "text": "Margins are thin.",
                        "sources": ["I2"],
                    }
                ],
            }
        )
    if step == "business_plan":
        return json.dumps(
            {
                "cost": "paid",  # exercises the free-first brief (ADR 0043 D2)
                "department": "strategy_research",
                "brief": "Pull the facts and lay out the pricing options.",
                "reply": "Asking Strategy & Research.",
            }
        )
    if step == "research":
        cited = OWNER_REF.findall(call.messages[0].content)[:1]
        return json.dumps(
            {
                "summary": "Your pricing notes.",
                "findings": [{"text": "Churn was 4% last quarter.", "sources": cited}],
                "options": [
                    {
                        "name": "Raise prices",
                        "cost": {
                            "level": "free",
                            "text": "No cost to try",
                            "sources": cited,
                        },
                        "free_alternative": None,
                        "points": [
                            {
                                "stance": "pro",
                                "text": "Margins are thin.",
                                "sources": cited,
                            }
                        ],
                    },
                    {
                        "name": "Keep prices",
                        "cost": {
                            "level": "free",
                            "text": "No cost to try",
                            "sources": cited,
                        },
                        "free_alternative": None,
                        "points": [
                            {
                                "stance": "con",
                                "text": "Margins are thin.",
                                "sources": cited,
                            }
                        ],
                    },
                ],
                "questions": [],
            }
        )
    if step == "engineering":
        cited = OWNER_REF.findall(call.messages[0].content)[:1]
        return json.dumps(
            {
                "summary": "One fix.",
                "items": [
                    {
                        "kind": "fix",
                        "title": "Reminders screen loses the due date",
                        "problem": {
                            "text": "The reminders screen loses the due date.",
                            "sources": cited,
                        },
                        "acceptance": [
                            {
                                "text": "Editing a reminder keeps its due date.",
                                "sources": cited,
                            }
                        ],
                        "out_of_scope": [],
                        "areas": ["apps/mobile/src/components"],
                        "prompt_body": {
                            "text": "Look at the reminder edit form; add a test.",
                            "sources": cited,
                        },
                    }
                ],
                "questions": [],
            }
        )
    if step == "engineering_review":
        return json.dumps({"verdict": "accept", "notes": "", "reply": "Drafted."})
    if step == "business_review":
        return json.dumps({"verdict": "accept", "notes": "", "reply": "Laid out."})
    if step == "review":
        return json.dumps({"verdict": "accept", "notes": "", "reply": "Noted."})
    if step == "brief":
        picked = list(dict.fromkeys(CHECKLIST_REF.findall(call.messages[0].content)))
        labels = ["first", *(["next"] * (len(picked) - 1))]
        return json.dumps(
            {
                "lines": [
                    {"ref": r, "label": lb}
                    for r, lb in zip(picked, labels, strict=True)
                ]
            }
        )
    msg = f"no smoke answer for {step}"
    raise AssertionError(msg)


def main(argv: list[str]) -> None:
    """Serve the app with the fake model on 127.0.0.1."""
    settings = Settings()
    if settings.environment is not Environment.LOCAL:
        msg = "smoke_core runs only with JARVIS_ENVIRONMENT=local"
        raise SystemExit(msg)
    app = create_app(settings)
    factory = app.state.session_factory
    app.state.gateway = Gateway(
        settings.role_models(),
        FakeProvider(responder=answer),
        make_spend_guard(factory, settings),
    )
    port = int(argv[0]) if argv else 8000
    uvicorn.run(app, host="127.0.0.1", port=port, log_config=None)


if __name__ == "__main__":
    main(sys.argv[1:])
