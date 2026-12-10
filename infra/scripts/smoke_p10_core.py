"""Run one real core for the Phase 10 smoke test (local only).

    JARVIS_ENVIRONMENT=local JARVIS_DATABASE_URL=... JARVIS_FEDERATION_ORIGIN=... \\
        SMOKE_PEERS=b-fed.tail2222.ts.net=8792 \
        python infra/scripts/smoke_p10_core.py 8791

``smoke_p10.py`` starts two of these, each with its own database, keys,
port and federation origin, then drives the whole federation flow between
them. Everything is the shipped app (routes, auth, approvals, the
executor's jobs, the inbox, the egress checks) except two network layers,
swapped *below* the egress checks, as the CI tests do:

- the ``federation`` network: a request to a peer's federation host goes to
  that peer core's local port (``SMOKE_PEERS``), with its Host header kept,
  instead of through a tailnet;
- Google: a fake in this process (no live call, no account), so a meeting
  hold can be made on this owner's Jarvis calendar. What it holds is
  written to ``SMOKE_CALENDAR_FILE`` for the smoke test to check.

It refuses to run unless the environment is ``local``, and it is not part
of the image.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx2
import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services/core/tests/support"))

from fake_google import FakeGoogle  # noqa: E402

from jarvis_core.app import create_app  # noqa: E402
from jarvis_core.google import client as google_client  # noqa: E402
from jarvis_core.google.connection import requested_scope  # noqa: E402
from jarvis_core.settings import Environment, Settings  # noqa: E402
from jarvis_executor import federation_send, google_write  # noqa: E402
from jarvis_guardian import egress  # noqa: E402


def peers() -> dict[str, int]:
    """``host=port,host=port`` from ``SMOKE_PEERS``."""
    out: dict[str, int] = {}
    for item in filter(None, os.environ.get("SMOKE_PEERS", "").split(",")):
        host, port = item.split("=", 1)
        out[host.strip().lower()] = int(port)
    return out


def bridge(routes: dict[str, int]) -> httpx2.MockTransport:
    """The network to the peers: the request, unchanged, to the peer core's
    local port. An unknown host has no route (as off the tailnet)."""

    def handle(request: httpx2.Request) -> httpx2.Response:
        port = routes.get(request.url.host.lower())
        if port is None:
            return httpx2.Response(502)
        with httpx2.Client(timeout=15, trust_env=False) as local:
            r = local.request(
                request.method,
                f"http://127.0.0.1:{port}{request.url.raw_path.decode()}",
                content=request.content,
                # Every header as sent (the pairing MAC rides in one); the
                # Host is the peer's federation name, as through its sidecar.
                headers={
                    **{
                        k: v
                        for k, v in request.headers.items()
                        if k.lower() not in ("host", "content-length")
                    },
                    "Host": request.url.host,
                },
            )
        return httpx2.Response(r.status_code, content=r.content)

    return httpx2.MockTransport(handle)


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8791
    settings = Settings()
    if settings.environment is not Environment.LOCAL:
        raise SystemExit("smoke_p10_core.py runs only with JARVIS_ENVIRONMENT=local")
    transport = bridge(peers())
    federation_send._default_client = lambda: egress.client(
        egress.Purpose.FEDERATION, transport=transport
    )
    # What the owner grants: read-only mail and the app-created calendar
    # (the smoke test connects with drafts off, calendar on).
    fake = FakeGoogle(scope=requested_scope(calendar=True))
    record = os.environ.get("SMOKE_CALENDAR_FILE")

    def handle(request: httpx2.Request) -> httpx2.Response:
        response = fake.handle(request)
        if record:  # the holds made, for smoke_p10.py to check (no secrets)
            Path(record).write_text(
                json.dumps({"calendars": fake.calendars, "events": fake.events})
            )
        return response

    google = httpx2.MockTransport(handle)
    google_write._default_factory = lambda: egress.client(
        egress.Purpose.GOOGLE_WRITE, transport=google
    )
    google_client._default_factory = lambda: egress.client(
        egress.Purpose.GOOGLE, transport=google
    )
    app = create_app(settings)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
