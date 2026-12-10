"""Run the real core for the Phase 3, 4 and 9 smoke test, with no real network.

    SMOKE_FAKE_STATE=/private/dir/fake.json JARVIS_ENVIRONMENT=local ... \\
        python infra/scripts/smoke_core_extra.py [port]

Like ``smoke_core.py`` (the real app, the scripted fake model), plus:

- **Google is the test fake** (``services/core/tests/support/fake_google.py``)
  *below* the egress checks: every Google request still passes the real URL,
  method and path allowlists (so a Gmail send would be refused there), and
  then reaches the fake instead of the network. The fake's inbox holds two
  messages that arrive at start: a bill and a meeting request.
- **Push** reaches a recorder that answers 201, so a subscription made by the
  smoke test never reaches a real push service.
- **Anything else** that asks for an egress client gets one whose transport
  refuses the request and records it: the run makes no real external call,
  and the smoke test fails if one was attempted.
- The fake model also answers the quarantined inbox reader by subject.

What the fakes saw is written to ``SMOKE_FAKE_STATE`` (a JSON file in a
private directory) after every request, for the smoke test to check. It
holds no tokens. Throwaway Google client settings and a VAPID key are made
here when the environment has none. It refuses to run unless the
environment is ``local``, and it is not part of the image.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services/core/tests/support"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx2  # noqa: E402
import uvicorn  # noqa: E402
from fake_google import FakeGoogle, gmail_message  # noqa: E402
from smoke_core import answer as base_answer  # noqa: E402
from smoke_local import local_database_url  # noqa: E402

from jarvis_agents import inbox_reader  # noqa: E402
from jarvis_agents.fake import FakeProvider  # noqa: E402
from jarvis_agents.gateway import Gateway, ProviderCall  # noqa: E402
from jarvis_core.google.connection import requested_scope  # noqa: E402
from jarvis_guardian import egress  # noqa: E402

BILL_ID = "b111"  # Gmail ids are hex
MEETING_ID = "a222"
ORIGIN = "http://localhost:8081"
LOCK = threading.Lock()


def _defaults() -> None:
    """Throwaway Google client settings and a VAPID key, unless given."""
    from jarvis_core.push.webpush import Vapid

    os.environ.setdefault("JARVIS_GOOGLE_CLIENT_ID", "smoke.apps.example")
    if "JARVIS_GOOGLE_CLIENT_SECRET" not in os.environ:
        os.environ["JARVIS_GOOGLE_CLIENT_SECRET"] = secrets.token_urlsafe(24)
    os.environ.setdefault("JARVIS_GOOGLE_REDIRECT_URI", f"{ORIGIN}/app/google-callback")
    if "JARVIS_VAPID_PRIVATE_KEY" not in os.environ:
        os.environ["JARVIS_VAPID_PRIVATE_KEY"] = Vapid.generate()
    os.environ.setdefault("JARVIS_VAPID_SUBJECT", "mailto:smoke@example.com")


def build_fake() -> FakeGoogle:
    """The fake Google with two messages that arrive now."""
    fake = FakeGoogle(scope=requested_scope(drafts=True, calendar=True))
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    fake.add(
        gmail_message(
            BILL_ID,
            plain="Your power bill of 84.20 USD is due in five days.",
            subject="Your power bill",
            ms=now_ms,
            message_id="<bill-1@power.example>",
        )
    )
    fake.add(
        gmail_message(
            MEETING_ID,
            plain="Can we meet in two days at 10:00 to plan the launch?",
            sender="Sam Lee <sam@friends.example>",
            subject="Planning meeting",
            ms=now_ms,
            message_id="<meet-1@friends.example>",
        )
    )
    return fake


def reader_answer(call: ProviderCall) -> str:
    """The inbox reader's typed answer, picked by the email's subject."""
    text = call.messages[-1].content if call.messages else ""
    today = datetime.now(UTC).date()
    if "Your power bill" in text:
        item = {
            "kind": "bill",
            "date": (today + timedelta(days=5)).isoformat(),
            "time": None,
            "amount": "84.20",
            "currency": "USD",
        }
    elif "Planning meeting" in text:
        item = {
            "kind": "meeting",
            "date": (today + timedelta(days=2)).isoformat(),
            "time": "10:00",
            "amount": None,
            "currency": None,
        }
    else:
        return json.dumps({"items": []})
    return json.dumps({"items": [item]})


def answer(call: ProviderCall) -> str:
    """``smoke_core.answer``, plus the inbox reader."""
    if call.response_schema is inbox_reader.READER_SCHEMA:
        return reader_answer(call)
    return base_answer(call)


class Recorder:
    """What the fakes saw, written to a private file after each request."""

    def __init__(self, fake: FakeGoogle, path: Path) -> None:
        self.fake = fake
        self.path = path
        self.push: list[str] = []
        self.refused: list[str] = []
        self.write()

    def write(self) -> None:
        fake = self.fake
        state: dict[str, Any] = {
            "google_requests": [f"{m} {u}" for m, u in fake.requests],
            "drafts": [
                {
                    "to": d["mime"]["To"],
                    "subject": d["mime"]["Subject"],
                    "in_reply_to": d["mime"]["In-Reply-To"],
                    "thread": d["thread"],
                }
                for d in fake.drafts.values()
            ],
            "calendars": len(fake.calendars),
            "events": [
                {
                    "summary": e.get("summary"),
                    "has_attendees": "attendees" in e,
                    "guests_can_invite": e.get("guestsCanInviteOthers"),
                }
                for e in fake.events.values()
            ],
            "event_params": fake.event_params,
            # Whether the stored refresh token was the one revoked; never the token.
            "revoked_refresh": [t == "1//refresh-token-abc" for t in fake.revoked],
            "push": self.push,
            "refused": self.refused,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(self.path)

    def google(self, request: httpx2.Request) -> httpx2.Response:
        with LOCK:
            response = self.fake.handle(request)
            self.write()
        return response

    def push_service(self, request: httpx2.Request) -> httpx2.Response:
        with LOCK:
            self.push.append(f"{request.method} {request.url.host}")
            self.write()
        return httpx2.Response(201)

    def refuse(self, request: httpx2.Request) -> httpx2.Response:
        with LOCK:
            self.refused.append(f"{request.method} {request.url.host}")
            self.write()
        msg = "smoke run: no real network"
        raise httpx2.ConnectError(msg, request=request)


def install(recorder: Recorder) -> None:
    """Every egress client gets a fake transport below the real checks."""
    real_client = egress.client
    real_async = egress.async_client

    def transport_for(purpose: egress.Purpose) -> httpx2.BaseTransport:
        if purpose in (egress.Purpose.GOOGLE, egress.Purpose.GOOGLE_WRITE):
            return httpx2.MockTransport(recorder.google)
        if purpose is egress.Purpose.PUSH:
            return httpx2.MockTransport(recorder.push_service)
        return httpx2.MockTransport(recorder.refuse)

    def client(purpose: egress.Purpose, **kwargs: Any) -> httpx2.Client:
        kwargs["transport"] = transport_for(purpose)
        return real_client(purpose, **kwargs)

    def refuse_async(request: httpx2.Request) -> httpx2.Response:
        return recorder.refuse(request)

    def async_client(purpose: egress.Purpose, **kwargs: Any) -> Any:
        kwargs["transport"] = httpx2.MockTransport(refuse_async)
        return real_async(purpose, **kwargs)

    egress.client = client
    egress.async_client = async_client


def main(argv: list[str]) -> None:
    """Serve the app on 127.0.0.1 with the fakes."""
    from jarvis_core.app import create_app
    from jarvis_core.llm.spend import make_spend_guard
    from jarvis_core.settings import Environment, Settings

    for name in ("JARVIS_DATABASE_URL", "JARVIS_MIGRATION_DATABASE_URL"):
        if name in os.environ:
            local_database_url(os.environ[name], name)
    _defaults()
    settings = Settings()
    if settings.environment is not Environment.LOCAL:
        msg = "smoke_core_extra runs only with JARVIS_ENVIRONMENT=local"
        raise SystemExit(msg)
    recorder = Recorder(build_fake(), Path(os.environ["SMOKE_FAKE_STATE"]))
    install(recorder)
    app = create_app(settings)
    app.state.gateway = Gateway(
        settings.role_models(),
        FakeProvider(responder=answer),
        make_spend_guard(app.state.session_factory, settings),
    )
    port = int(argv[0]) if argv else 8000
    uvicorn.run(app, host="127.0.0.1", port=port, log_config=None)


if __name__ == "__main__":
    main(sys.argv[1:])
