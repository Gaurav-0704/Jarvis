"""The smoke core for Phases 6, 8 and 11 (#551): ``smoke_core.py`` plus
three test doubles, for the local smoke test only.

    SMOKE_PUSH_LOG=/tmp/pushes.jsonl SMOKE_LADDER_SECONDS=20 \\
        python infra/scripts/smoke_core_p6.py [port]

Everything else is ``smoke_core.py``: the real app from the environment with
the scripted fake model. On top of it:

* **Pushes stay here.** ``push.service.http_transport`` is replaced by one
  that appends each push (time, urgency, topic and the encrypted body, which
  only the smoke script's own subscription key can open) to
  ``SMOKE_PUSH_LOG`` and answers 201. No push service is ever called.
* **The emergency ladder in seconds.** The repeats come 5, 15 and 30
  minutes after a finding, then hourly; here every ``SMOKE_LADDER_SECONDS``
  instead, so a run sees several repeats, and their stop, in minutes.
* **What the model sees, written back.** Marketing's draft ends with the
  owner's own words as the model received them, so the smoke script can see
  the gateway's data-loss filter ran before the model call. When the
  owner's newest request asks "with a repro card" (or "password"),
  Engineering's item carries a card number and a code (or a password) of
  the model's own, made up here at run time: the smoke script checks the
  filing card redacts the first and the item check refuses the second.

It refuses to run unless the environment is ``local`` (as ``smoke_core``).
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import sys
import time
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import smoke_core

from jarvis_agents.fake import StepScript
from jarvis_agents.gateway import ProviderCall
from jarvis_core.emergency import alerts
from jarvis_core.push import service as push

PUSH_LOG = Path(os.environ["SMOKE_PUSH_LOG"])
LADDER = timedelta(seconds=int(os.environ.get("SMOKE_LADDER_SECONDS", "20")))
OWNER_LINE = "] owner:"
SCRIPTED = smoke_core.answer  # the original, before main() swaps it
# The owner's newest request asks for the model's own secrets in its item.
CARD_MARK = "with a repro card"
PASSWORD_MARK = "with a repro password"  # noqa: S105 - a request phrase, not a password


def recording_transport(endpoint: str, headers: dict[str, str], body: bytes) -> int:
    """Record the push instead of sending it (see the module docstring)."""
    entry = {
        "t": time.time(),
        "urgency": headers.get("Urgency", ""),
        "topic": headers.get("Topic", ""),
        "body": base64.b64encode(body).decode(),
    }
    with PUSH_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return 201


def compressed_offset(attempt: int) -> timedelta:
    """The ``attempt``-th repeat, every ``LADDER`` instead of minutes, hours."""
    return LADDER * (attempt + 1)


def _card() -> str:
    """A Luhn-valid 16-digit number, made up at run time."""
    digits = [4] + [secrets.randbelow(10) for _ in range(14)]
    total = 0
    for i, d in enumerate(reversed(digits)):
        total += (d * 2 - 9 if d * 2 > 9 else d * 2) if i % 2 == 0 else d
    return "".join(map(str, digits)) + str((10 - total % 10) % 10)


# The model's own made-up secrets for the engineering item, written where the
# smoke script reads them (it checks the filing card has none of them).
MODEL_SECRETS = {
    "card": _card(),
    "code": str(100000 + secrets.randbelow(900000)),
    "password": "Pw" + base64.b32encode(os.urandom(10)).decode().lower(),
}


def answer(call: ProviderCall) -> str:
    """``smoke_core.answer``, with the two additions above."""
    out = SCRIPTED(call)
    step = StepScript.step_of(call)
    if step == "content":
        seen = " ".join(
            line.split(OWNER_LINE, 1)[1].strip()
            for m in call.messages
            for line in m.content.splitlines()
            if OWNER_LINE in line
        )
        data = json.loads(out)
        data["drafts"][0]["body"] += " Notes: " + seen
        return json.dumps(data)
    if step == "engineering":
        owner = [
            line
            for m in call.messages
            for line in m.content.splitlines()
            if OWNER_LINE in line
        ]
        latest = owner[-1] if owner else ""  # the request being worked
        data = json.loads(out)
        problem = data["items"][0]["problem"]
        if CARD_MARK in latest:
            problem["text"] += (
                f" Repro card {MODEL_SECRETS['card']}, code {MODEL_SECRETS['code']}."
            )
        elif PASSWORD_MARK in latest:
            problem["text"] += f" Repro password: {MODEL_SECRETS['password']}"
        return json.dumps(data)
    return out


def main(argv: list[str]) -> None:
    """Patch, then serve as ``smoke_core`` does."""
    secrets_file = os.environ.get("SMOKE_MODEL_SECRETS")
    if secrets_file:
        Path(secrets_file).write_text(json.dumps(MODEL_SECRETS), encoding="utf-8")
    push.http_transport = recording_transport
    # Every push goes through send(), which reads this global at call time
    # (nothing in the core imports the transport by name), so no push can
    # reach the real push service.
    alerts.offset = compressed_offset
    smoke_core.answer = answer
    smoke_core.main(argv)


if __name__ == "__main__":
    main(sys.argv[1:])
