"""End-to-end smoke test for Phases 3, 4 and 9, against a running core.

    SMOKE_BASE_URL=http://127.0.0.1:8766 SMOKE_BOOTSTRAP_TOKEN=... \\
        SMOKE_DATABASE_URL=... SMOKE_FAKE_STATE=/private/dir/fake.json \\
        python infra/scripts/smoke_p3_p4_p9.py

Run it against ``infra/scripts/smoke_core_extra.py`` on a fresh database
(``smoke-ci.sh`` does both with ``SMOKE_EXTRA=1``): the real core from source
with the scripted fake model, the test fake Google below the real egress
checks, a push recorder, and every other outbound request refused. It drives
the HTTP API the way the app does (passkeys from the test software
authenticator, a DPoP proof on every request), and reads what the fakes saw
from ``SMOKE_FAKE_STATE``.

- Phase 3, Google: connect after a passkey step-up, sync and read, the
  checklist with source links, a draft reply approved by passkey and created
  as a draft (never sent), an assistant calendar event with no guests, stop
  all outbound refusing an approved draft, disconnect clearing the data.
- Phase 9: the web app at /app/ with its manifest, icons and service worker
  (when ``SMOKE_EXPECT_WEB=1`` and the core serves a web build), and web
  push subscribe and unsubscribe.
- Phase 4, devices: a link code, verify, the match check, claim with a curly
  apostrophe in the name, the existing passkeys excluded, revoking a device
  ending its links and sessions, and the link rate limit.

It registers the first owner, so run it only against an empty deployment.
It prints no secrets: tokens, codes and match numbers are never printed.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx2 as httpx
from smoke import (
    BASE,
    BOOT,
    ORIGIN,
    RP_ID,
    _summary,
    _wait,
    check,
)
from smoke_local import local_database_url
from softauthn import KEYS, ClientKey, DPoPAuth, SoftAuthenticator

EXPECT_WEB = os.environ.get("SMOKE_EXPECT_WEB", "1") == "1"
STATE = Path(os.environ["SMOKE_FAKE_STATE"])
DATABASE_URL = local_database_url(
    os.environ["SMOKE_DATABASE_URL"], "SMOKE_DATABASE_URL"
)
CODE = "4/good-code-123"  # the fake Google's one authorization code
SEND_PATHS = ("/send", "/messages/send", "/drafts/send")

Headers = dict[str, str]


def main() -> int:
    """Run the smoke test. Returns a process exit code."""
    c = httpx.Client(base_url=BASE, timeout=15, auth=DPoPAuth())
    laptop = SoftAuthenticator(rp_id=RP_ID, origin=ORIGIN)
    owner = _bootstrap(c, laptop)
    if owner is None:
        return _summary()
    _google(c, owner, laptop)
    _web(c, owner)
    _devices(c, owner, laptop)
    seen = _fake_state()
    check(
        "no real external call attempted",
        seen.get("refused") == [],
        str(seen.get("refused")),
    )
    return _summary()


# --- helpers -----------------------------------------------------------------------


def _bootstrap(c: httpx.Client, laptop: SoftAuthenticator) -> Headers | None:
    """The first owner, with a passkey and a session."""
    boot = {"X-Bootstrap-Token": BOOT}
    r = c.post(
        "/auth/register/options",
        json={"display_name": "Smoke Owner", "device_name": "Smoke laptop"},
        headers=boot,
    )
    check("bootstrap options 200", r.status_code == 200, str(r.status_code))
    if r.status_code != 200:
        return None
    ceremony = r.json()
    r = c.post(
        "/auth/register/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": laptop.register(ceremony["options"]),
        },
        headers=boot,
    )
    check("bootstrap verify 200", r.status_code == 200, str(r.status_code))
    if r.status_code != 200:
        return None
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _step_up(c: httpx.Client, who: Headers, auth: SoftAuthenticator) -> int:
    """A passkey step-up for this session; the verify status."""
    r = c.post("/auth/step-up/options", headers=who)
    if not r.is_success:
        return r.status_code
    ceremony = r.json()
    r = c.post(
        "/auth/step-up/verify",
        json={
            "challenge_id": ceremony.get("challenge_id"),
            "credential": auth.assert_(ceremony.get("options", {})),
        },
        headers=who,
    )
    return r.status_code


def _approve(
    c: httpx.Client, who: Headers, auth: SoftAuthenticator, approval_id: str
) -> httpx.Response:
    """Approve one card with a passkey assertion, as the app's approve sheet."""
    r = c.post(f"/approvals/{approval_id}/approve/options", headers=who)
    if not r.is_success:
        return r
    ceremony = r.json()
    return c.post(
        f"/approvals/{approval_id}/approve/verify",
        json={
            "challenge_id": ceremony.get("challenge_id"),
            "credential": auth.assert_(ceremony.get("options", {})),
        },
        headers=who,
    )


def _exec_status(c: httpx.Client, who: Headers, approval_id: str) -> dict[str, Any]:
    """The approval once the executor has settled it (or the last seen)."""
    settled = ("executed", "refused", "failed")
    value: dict[str, Any] = _wait(
        lambda: c.get(f"/approvals/{approval_id}", headers=who).json(),
        lambda a: a.get("exec_status") in settled,
        45,
    )
    return value


def _fake_state() -> dict[str, Any]:
    """What the fake Google, the push recorder and the network guard saw."""
    try:
        data: dict[str, Any] = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data


def _age_sessions(c: httpx.Client, who: Headers) -> None:
    """Move this owner's last passkey proof past the step-up window."""
    from sqlalchemy import create_engine, text

    from jarvis_core.settings import normalise_database_url

    owner_id = c.get("/auth/me", headers=who).json()["user_id"]
    engine = create_engine(normalise_database_url(DATABASE_URL))
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE sessions SET authenticated_at = now() - interval '1 hour' "
                "WHERE owner_id = :o"
            ),
            {"o": owner_id},
        )
    engine.dispose()


def _actions(c: httpx.Client, who: Headers) -> list[str]:
    r = c.get("/activity?limit=100", headers=who)
    return [e["action"] for e in r.json().get("items", [])] if r.is_success else []


# --- Phase 3: Google ---------------------------------------------------------------


def _google(c: httpx.Client, owner: Headers, laptop: SoftAuthenticator) -> None:
    """Connect, read, checklist, draft, event, stop all outbound, disconnect."""
    r = c.get("/google", headers=owner)
    g = r.json() if r.is_success else {}
    check(
        "google configured, not connected",
        g.get("configured") is True and g.get("connected") is False,
        str(r.status_code),
    )
    check("step-up before connect 204", _step_up(c, owner, laptop) == 204)
    r = c.post(
        "/google/connect", json={"drafts": True, "calendar": True}, headers=owner
    )
    url = r.json().get("authorization_url", "") if r.is_success else ""
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    scopes = set(query.get("scope", [""])[0].split())
    check(
        "connect gives Google's consent URL",
        parts.netloc == "accounts.google.com"
        and query.get("code_challenge_method") == ["S256"],
        str(r.status_code),
    )
    check(
        "asks for read, compose and app calendar only (no send)",
        scopes
        == {
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.compose",
            "https://www.googleapis.com/auth/calendar.app.created",
        },
        str(sorted(s.rsplit("/", 1)[-1] for s in scopes)),
    )
    state = query.get("state", [""])[0]
    r = c.post(
        "/google/callback",
        json={"code": "4/wrong-code-999", "state": state},
        headers=owner,
    )
    check("a refused code is refused", r.status_code == 400, str(r.status_code))
    # The refused exchange spent this state; start again for the real code.
    r = c.post(
        "/google/connect", json={"drafts": True, "calendar": True}, headers=owner
    )
    url = r.json().get("authorization_url", "") if r.is_success else ""
    state = parse_qs(urlsplit(url).query).get("state", [""])[0]
    r = c.post("/google/callback", json={"code": CODE, "state": state}, headers=owner)
    body = r.json() if r.is_success else {}
    check(
        "callback connects the account",
        body.get("connected") is True and body.get("account") == "owner@example.com",
        str(r.status_code),
    )

    # The connect queues a sync; the reader then reads each email (fake model).
    def read_emails() -> list[dict[str, Any]]:
        r = c.get("/email", headers=owner)
        items: list[dict[str, Any]] = r.json().get("items", []) if r.is_success else []
        return items

    emails = _wait(
        read_emails,
        lambda items: (
            len(items) == 2 and all(e["read_status"] == "read" for e in items)
        ),
        60,
    )
    check(
        "sync brought in both emails, both read",
        len(emails) == 2 and all(e["read_status"] == "read" for e in emails),
        str([(e.get("subject"), e.get("read_status")) for e in emails]),
    )
    by_subject = {e["subject"]: e for e in emails}
    bill = by_subject.get("Your power bill", {})
    meeting = by_subject.get("Planning meeting", {})
    bill_items = bill.get("items", [])
    meeting_items = meeting.get("items", [])
    check(
        "the reader found the bill (typed fields only)",
        len(bill_items) == 1
        and bill_items[0]["kind"] == "bill"
        and bill_items[0]["currency"] == "USD",
        str(bill_items),
    )
    check(
        "the reader found the meeting with a time",
        len(meeting_items) == 1
        and meeting_items[0]["kind"] == "meeting"
        and meeting_items[0]["at_time"] is not None,
        str(meeting_items),
    )
    r = c.get("/google", headers=owner)
    g = r.json() if r.is_success else {}
    check(
        "status: connected, drafts and calendar on",
        g.get("connected") is True
        and g.get("drafts_enabled") is True
        and g.get("calendar_enabled") is True
        and g.get("emails") == 2,
        str({k: g.get(k) for k in ("status", "emails", "last_sync_outcome")}),
    )

    _checklist(c, owner, bill, bill_items)
    _draft_reply(c, owner, laptop, meeting)
    _calendar_event(c, owner, laptop, meeting_items)
    _stop_all(c, owner, laptop, bill)
    _disconnect(c, owner)


def _checklist(
    c: httpx.Client, owner: Headers, bill: dict[str, Any], items: list[dict[str, Any]]
) -> None:
    """The email item reaches the morning checklist, linked to its email."""
    item_id = items[0]["id"] if items else "x"
    r = c.get(
        "/sources",
        params=[("ref", f"email_item:{item_id}"), ("ref", f"email:{bill.get('id')}")],
        headers=owner,
    )
    links = {s["ref"]: s["link"] for s in r.json()} if r.is_success else {}
    want = f"/email/{bill.get('id')}"
    check(
        "the item and its email link to the email",
        links.get(f"email_item:{item_id}") == want
        and links.get(f"email:{bill.get('id')}") == want,
        str(r.status_code),
    )
    r = c.get(want, headers=owner)
    check(
        "the source link opens the email",
        r.is_success and "84.20" in r.json().get("body", ""),
        str(r.status_code),
    )
    r = c.get(f"/sources?ref=email:{uuid.uuid4()}", headers=owner)
    check(
        "an unknown email has no link",
        r.is_success and r.json()[0]["link"] is None,
        str(r.status_code),
    )

    # The morning brief job builds the checklist in code from open items.
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from jarvis_core import jobs
    from jarvis_core.settings import normalise_database_url

    engine = create_engine(normalise_database_url(DATABASE_URL))
    owner_id = uuid.UUID(c.get("/auth/me", headers=owner).json()["user_id"])
    today = datetime.now(UTC).date().isoformat()
    with Session(engine) as db, db.begin():
        jobs.enqueue(db, owner_id=owner_id, kind="morning_brief", key=today)
    engine.dispose()

    def daily_brief() -> dict[str, Any] | None:
        tasks = c.get("/tasks", headers=owner).json()["items"]
        task = next((t for t in tasks if t["title"] == "Daily"), None)
        if task is None:
            return None
        msgs = c.get(f"/tasks/{task['id']}/messages", headers=owner).json()["items"]
        return next((m for m in msgs if m["body"].startswith("Morning brief")), None)

    brief = _wait(daily_brief, lambda m: m is not None, 75)
    text = (brief or {}).get("body", "")
    check(
        "morning checklist lists the bill from the email",
        "power.example" in text and "84.20" in text,
        repr(text[:160]),
    )
    ver = (brief or {}).get("verification") or {}
    cited = [s.get("link") for cl in ver.get("claims", []) for s in cl["sources"]]
    check(
        "checklist line cites the email with a link",
        ver.get("passed") is True and want in cited,
        str(cited),
    )


def _draft_reply(
    c: httpx.Client, owner: Headers, laptop: SoftAuthenticator, meeting: dict[str, Any]
) -> None:
    """Draft reply -> passkey approval -> executor -> a Gmail draft, not sent."""
    r = c.post(
        f"/email/{meeting.get('id')}/reply-draft",
        json={"body": "Yes, 10:00 works for me."},
        headers=owner,
    )
    approval_id = r.json().get("approval_id", "") if r.is_success else ""
    check("draft reply proposed for approval", bool(approval_id), str(r.status_code))
    r = c.get(f"/approvals/{approval_id}", headers=owner)
    card = r.json() if r.is_success else {}
    check(
        "the card is a draft to the sender, not a send",
        card.get("action") == "email.draft.create"
        and card.get("status") == "pending"
        and "sam@friends.example" in str(card.get("payload", {}).get("to")),
        str(card.get("action")),
    )
    check(
        "nothing is created before approval",
        _fake_state().get("drafts") == [],
        str(len(_fake_state().get("drafts", []))),
    )
    r = _approve(c, owner, laptop, approval_id)
    check(
        "passkey approval 200",
        r.status_code == 200 and r.json().get("status") == "approved",
        str(r.status_code),
    )
    done = _exec_status(c, owner, approval_id)
    check(
        "executor ran the approved draft",
        done.get("exec_status") == "executed",
        str(done.get("exec_status")),
    )
    seen = _fake_state()
    drafts = seen.get("drafts", [])
    check(
        "one Gmail draft, a reply in the thread",
        len(drafts) == 1
        and drafts[0]["subject"] == "Re: Planning meeting"
        and drafts[0]["in_reply_to"] == "<meet-1@friends.example>"
        and "sam@friends.example" in (drafts[0]["to"] or ""),
        str([d.get("subject") for d in drafts]),
    )
    sends = [u for u in seen.get("google_requests", []) if u.endswith(SEND_PATHS)]
    check("nothing was sent", sends == [], str(sends))
    actions = _actions(c, owner)
    check(
        "activity: proposed, approved, executed",
        {"approval.proposed", "approval.approved", "execute.done"} <= set(actions),
        str(sorted(a for a in set(actions) if a.startswith(("approval", "execute")))),
    )
    again = _approve(c, owner, laptop, approval_id)
    check(
        "an approval can't be used twice",
        again.status_code == 409,
        str(again.status_code),
    )


def _calendar_event(
    c: httpx.Client,
    owner: Headers,
    laptop: SoftAuthenticator,
    items: list[dict[str, Any]],
) -> None:
    """An event on the assistant's own calendar, with no guests."""
    item_id = items[0]["id"] if items else "x"
    r = c.post(
        f"/email/items/{item_id}/propose-event",
        json={"duration_minutes": 30},
        headers=owner,
    )
    approval_id = r.json().get("approval_id", "") if r.is_success else ""
    check("event proposed for approval", bool(approval_id), str(r.status_code))
    card = c.get(f"/approvals/{approval_id}", headers=owner).json()
    payload = card.get("payload", {})
    check(
        "the event card has no guests field",
        card.get("action") == "calendar.event.create"
        and not {"attendees", "guests"} & set(payload),
        str(sorted(payload)),
    )
    r = _approve(c, owner, laptop, approval_id)
    check("event approved 200", r.status_code == 200, str(r.status_code))
    done = _exec_status(c, owner, approval_id)
    check(
        "executor created the event",
        done.get("exec_status") == "executed",
        str(done.get("exec_status")),
    )
    seen = _fake_state()
    events = seen.get("events", [])
    params = seen.get("event_params", [])
    check(
        "one event on the assistant's own calendar, no attendees",
        seen.get("calendars") == 1
        and len(events) == 1
        and events[0]["has_attendees"] is False,
        str(events),
    )
    check(
        "every event request said sendUpdates=none",
        len(params) >= 1 and all(p.get("sendUpdates") == "none" for p in params),
        str(params),
    )
    check(
        "guests can't invite others",
        len(events) == 1 and events[0]["guests_can_invite"] is False,
        str([e.get("guests_can_invite") for e in events]),
    )
    start = datetime.now(UTC) - timedelta(days=1)
    r = c.get(
        "/calendar/events",
        params={
            "start": start.isoformat(),
            "end": (start + timedelta(days=10)).isoformat(),
        },
        headers=owner,
    )
    listed = r.json() if r.is_success else []
    check(
        "the event shows in the app's calendar",
        len(listed) == 1 and listed[0]["title"].startswith("Meeting"),
        str(r.status_code),
    )


def _stop_all(
    c: httpx.Client, owner: Headers, laptop: SoftAuthenticator, bill: dict[str, Any]
) -> None:
    """Stop all outbound: an approved draft is refused, and stays refused."""
    r = c.put("/settings/outbound", json={"stopped": True}, headers=owner)
    check(
        "stop all outbound on",
        r.is_success and r.json().get("stopped") is True,
        str(r.status_code),
    )
    r = c.post(
        f"/email/{bill.get('id')}/reply-draft",
        json={"body": "Thanks, paid."},
        headers=owner,
    )
    approval_id = r.json().get("approval_id", "") if r.is_success else ""
    r = _approve(c, owner, laptop, approval_id)
    check("approved while stopped", r.status_code == 200, str(r.status_code))
    done = _exec_status(c, owner, approval_id)
    check(
        "executor refuses it: outbound stopped",
        done.get("exec_status") == "refused"
        and done.get("exec_error") == "outbound_stopped",
        f"{done.get('exec_status')}:{done.get('exec_error')}",
    )
    check(
        "no second draft was created",
        len(_fake_state().get("drafts", [])) == 1,
    )
    # Resuming needs a recent passkey: age this session's last one past the
    # step-up window, as if the owner came back later.
    _age_sessions(c, owner)
    r = c.put("/settings/outbound", json={"stopped": False}, headers=owner)
    check(
        "resume without a recent passkey 403",
        r.status_code == 403 and r.json().get("detail") == "step_up_required",
        str(r.status_code),
    )
    check(
        "still stopped after the refused resume",
        c.get("/settings/outbound", headers=owner).json().get("stopped") is True,
    )
    _step_up(c, owner, laptop)
    r = c.put("/settings/outbound", json={"stopped": False}, headers=owner)
    check(
        "resume after a passkey step-up",
        r.is_success and r.json().get("stopped") is False,
        str(r.status_code),
    )
    later = c.get(f"/approvals/{approval_id}", headers=owner).json()
    check(
        "the refused draft is not run after resume",
        later.get("exec_status") == "refused"
        and len(_fake_state().get("drafts", [])) == 1,
        str(later.get("exec_status")),
    )


def _disconnect(c: httpx.Client, owner: Headers) -> None:
    """Disconnect revokes the grant and deletes the Google data."""
    r = c.post("/google/disconnect", headers=owner)
    receipt = r.json() if r.is_success else {}
    counts = receipt.get("counts", {})
    check(
        "disconnect revokes and leaves a receipt",
        r.status_code == 200
        and receipt.get("revocation") == "revoked"
        and counts.get("email_messages") == 2
        and counts.get("tokens") == 1,
        str(counts),
    )
    check(
        "Google was told to revoke the stored grant",
        _fake_state().get("revoked_refresh") == [True],
    )
    r = c.get("/google", headers=owner)
    g = r.json() if r.is_success else {}
    check(
        "status: not connected, receipt kept",
        g.get("connected") is False
        and [x["id"] for x in g.get("receipts", [])][:1] == [receipt.get("id")],
        str(g.get("status")),
    )
    r = c.get("/email", headers=owner)
    check(
        "emails deleted",
        r.is_success and r.json().get("items") == [],
        str(r.status_code),
    )
    r = c.post("/google/disconnect", headers=owner)
    check("second disconnect 404", r.status_code == 404, str(r.status_code))
    check(
        "disconnect is in the activity log", "google.disconnect" in _actions(c, owner)
    )


# --- Phase 9: web app and push -----------------------------------------------------


def _web(c: httpx.Client, owner: Headers) -> None:
    """The installable web app, and web push subscribe and unsubscribe."""
    if EXPECT_WEB:
        r = c.get("/", follow_redirects=False)
        check(
            "GET / -> /app/",
            r.status_code == 307 and r.headers.get("location") == "/app/",
            str(r.status_code),
        )
        r = c.get("/app/")
        check(
            "web app shell links its manifest",
            r.status_code == 200 and "manifest.webmanifest" in r.text,
            str(r.status_code),
        )
        r = c.get("/app/manifest.webmanifest")
        manifest = r.json() if r.is_success else {}
        check(
            "manifest: standalone app scoped to /app/",
            manifest.get("start_url") == "/app/"
            and manifest.get("scope") == "/app/"
            and manifest.get("display") == "standalone",
            str(r.status_code),
        )
        icons = manifest.get("icons", [])
        sizes = {i.get("sizes") for i in icons}
        check(
            "manifest has 192, 512 and maskable icons",
            {"192x192", "512x512"} <= sizes
            and any("maskable" in i.get("purpose", "") for i in icons),
            str(sorted(s for s in sizes if s)),
        )
        bad = []
        for icon in icons:
            r = c.get(icon["src"])
            if r.status_code != 200 or r.headers.get("content-type") != "image/png":
                bad.append(f"{icon['src']}:{r.status_code}")
        check("every manifest icon is served as PNG", bool(icons) and not bad, str(bad))
        r = c.get("/app/sw.js")
        check(
            "service worker served",
            r.status_code == 200 and "javascript" in r.headers.get("content-type", ""),
            str(r.status_code),
        )
        r = c.get("/app/settings/devices")
        check(
            "a deep link gets the app shell with its CSP",
            r.status_code == 200
            and "script-src 'self'" in r.headers.get("content-security-policy", ""),
            str(r.status_code),
        )

    r = c.get("/push/config", headers=owner)
    cfg = r.json() if r.is_success else {}
    check(
        "push config has the public key, not subscribed",
        bool(cfg.get("public_key")) and cfg.get("subscribed") is False,
        str(r.status_code),
    )
    sub = _browser_subscription("https://fcm.googleapis.com/fcm/send/")
    r = c.put("/push/subscription", json=sub, headers=owner)
    check("push subscribe 204", r.status_code == 204, str(r.status_code))
    cfg = c.get("/push/config", headers=owner).json()
    check("push config shows subscribed", cfg.get("subscribed") is True)
    r = c.put(
        "/push/subscription",
        json=_browser_subscription("https://push.example.com/"),
        headers=owner,
    )
    check("a non-push-service endpoint 400", r.status_code == 400, str(r.status_code))
    r = c.delete("/push/subscription", headers=owner)
    check("push unsubscribe 204", r.status_code == 204, str(r.status_code))
    cfg = c.get("/push/config", headers=owner).json()
    check("push config shows unsubscribed", cfg.get("subscribed") is False)
    actions = _actions(c, owner)
    check(
        "push subscribe and unsubscribe audited",
        {"push.subscribe", "push.unsubscribe"} <= set(actions),
    )


def _browser_subscription(prefix: str) -> dict[str, Any]:
    """A subscription shaped like a browser's (a real P-256 key, 16-byte auth)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    def b64u(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).decode().rstrip("=")

    key = ec.generate_private_key(ec.SECP256R1()).public_key()
    p256dh = key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return {
        "endpoint": f"{prefix}{uuid.uuid4()}",
        "keys": {"p256dh": b64u(p256dh), "auth": b64u(os.urandom(16))},
    }


# --- Phase 4: devices --------------------------------------------------------------


class NewDevice:
    """A second device: its own passkey and its own DPoP key."""

    def __init__(self, c: httpx.Client, name: str) -> None:
        self.c = c
        self.name = name
        self.auth = SoftAuthenticator(rp_id=RP_ID, origin=ORIGIN)
        self.key = ClientKey()
        self.link_id = ""

    def _proof(self, path: str) -> Headers:
        return {"DPoP": self.key.proof("POST", f"{BASE}{path}")}

    def redeem(self, code: str) -> httpx.Response:
        return self.c.post(
            "/auth/link/options", json={"code": code, "device_name": self.name}
        )

    def verify(self, ceremony: dict[str, Any]) -> httpx.Response:
        r = self.c.post(
            "/auth/link/verify",
            json={
                "challenge_id": ceremony.get("challenge_id"),
                "credential": self.auth.register(ceremony.get("options", {})),
            },
            headers=self._proof("/auth/link/verify"),
        )
        if r.status_code == 200:
            self.link_id = r.json()["link_id"]
        return r

    def claim(self) -> httpx.Response:
        r = self.c.post(
            "/auth/link/claim",
            json={"link_id": self.link_id, "keep": False},
            headers=self._proof("/auth/link/claim"),
        )
        if r.status_code == 200:
            KEYS[r.json()["token"]] = self.key
        return r


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _devices(c: httpx.Client, owner: Headers, laptop: SoftAuthenticator) -> None:
    """Link a phone with a code, then revoke it; the link rate limit."""
    _step_up(c, owner, laptop)
    r = c.post("/auth/links", headers=owner)
    started = r.json() if r.is_success else {}
    check(
        "link code issued, not cached",
        r.status_code == 200 and r.headers.get("cache-control") == "no-store",
        str(r.status_code),
    )
    phone = NewDevice(c, "Sam\u2019s phone")  # a curly apostrophe, as iOS types it
    r = phone.redeem(started.get("code", ""))
    ceremony = r.json() if r.is_success else {}
    check("link code accepted", r.status_code == 200, str(r.status_code))
    excluded = {
        e.get("id") for e in ceremony.get("options", {}).get("excludeCredentials", [])
    }
    # The browser refuses to make a second passkey for an excluded one; the
    # app then shows its "already has a passkey, sign in instead" message.
    check(
        "the account's existing passkey is excluded",
        _b64u(laptop.credential_id) in excluded,
        f"{len(excluded)} excluded",
    )
    r = phone.verify(ceremony)
    match = r.json().get("match", "") if r.is_success else ""
    check("new device verified, shows a match number", len(match) == 6)
    r = c.get(f"/auth/links/{phone.link_id}", headers=owner)
    status = r.json() if r.is_success else {}
    check(
        "owner sees the name with a plain apostrophe, not the match",
        status.get("status") == "verified"
        and status.get("device_name") == "Sam's phone"
        and status.get("match") is None,
        str(status.get("device_name")),
    )
    r = phone.claim()
    check("claim waits for the owner", r.status_code == 202, str(r.status_code))
    wrong = "000000" if match != "000000" else "111111"
    r = c.post(
        f"/auth/links/{phone.link_id}/confirm", json={"match": wrong}, headers=owner
    )
    check(
        "a wrong match is refused with tries left",
        r.status_code == 400 and r.headers.get("x-tries-left") is not None,
        str(r.status_code),
    )
    r = c.post(
        f"/auth/links/{phone.link_id}/confirm", json={"match": match}, headers=owner
    )
    check("owner confirms the match 204", r.status_code == 204, str(r.status_code))
    r = phone.claim()
    phone_token = r.json().get("token", "") if r.status_code == 200 else ""
    check(
        "claim gives the phone a session, not cached",
        r.status_code == 200 and r.headers.get("cache-control") == "no-store",
        str(r.status_code),
    )
    phone_h = {"Authorization": f"Bearer {phone_token}"}
    check("second claim 410", phone.claim().status_code == 410)
    r = c.get("/auth/me", headers=phone_h)
    check("phone session works", r.status_code == 200, str(r.status_code))
    devices = c.get("/auth/devices", headers=owner).json()
    names = sorted(d["name"] for d in devices)
    check("device list has both", names == ["Sam's phone", "Smoke laptop"], str(names))
    phone_id = next((d["id"] for d in devices if d["name"] == "Sam's phone"), "")

    # The same passkey can't be added twice: a device that already has one
    # for this account (the laptop) is refused if it tries to link anyway.
    _step_up(c, owner, laptop)
    r = c.post("/auth/links", headers=owner)
    twin = NewDevice(c, "Laptop again")
    twin.auth = laptop  # the same authenticator, so the same credential
    r = twin.redeem(r.json().get("code", "") if r.is_success else "")
    r = twin.verify(r.json() if r.is_success else {})
    check(
        "re-registering an existing passkey is refused",
        r.status_code == 401 and not twin.link_id,
        str(r.status_code),
    )
    names = sorted(d["name"] for d in c.get("/auth/devices", headers=owner).json())
    check("no device was added for it", names == ["Sam's phone", "Smoke laptop"])
    laptop_id = next((d["id"] for d in devices if d["name"] == "Smoke laptop"), "")

    # A linked session isn't a fresh sign-in: it needs its own passkey first.
    r = c.post("/auth/links", headers=phone_h)
    check(
        "linked session needs a step-up to link another",
        r.status_code == 403 and r.json().get("detail") == "step_up_required",
        str(r.status_code),
    )
    check(
        "phone steps up with its own passkey", _step_up(c, phone_h, phone.auth) == 204
    )
    r = c.post("/auth/links", headers=phone_h)
    phone_link = r.json() if r.is_success else {}
    check("phone starts a link", r.status_code == 200, str(r.status_code))

    # Revoking the phone ends its sessions, its passkey and the links it started.
    _step_up(c, owner, laptop)
    r = c.delete(f"/auth/devices/{phone_id}", headers=owner)
    check("revoke the phone 204", r.status_code == 204, str(r.status_code))
    r = c.get("/auth/me", headers=phone_h)
    check("phone session ended", r.status_code == 401, str(r.status_code))
    ceremony = c.post("/auth/login/options").json()
    r = c.post(
        "/auth/login/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": phone.auth.assert_(ceremony["options"]),
        },
    )
    check("phone passkey refused", r.status_code == 401, str(r.status_code))
    r = c.get(f"/auth/links/{phone_link.get('link_id')}", headers=owner)
    check(
        "the phone's waiting link is cancelled",
        r.is_success and r.json().get("status") == "cancelled",
        str(r.json().get("status") if r.is_success else r.status_code),
    )
    tablet = NewDevice(c, "Tablet")
    r = tablet.redeem(phone_link.get("code", ""))
    check("its code no longer works", r.status_code == 401, str(r.status_code))
    r = c.delete(f"/auth/devices/{laptop_id}", headers=owner)
    check(
        "the last device can't be revoked",
        r.status_code == 409 and r.json().get("detail") == "cannot_revoke_last_device",
        str(r.status_code),
    )
    r = c.get("/auth/me", headers=owner)
    check("owner session unaffected", r.status_code == 200, str(r.status_code))

    # Guessing codes: five redemptions per address per 15 minutes. From a
    # second loopback address, so this bucket starts empty.
    with httpx.Client(
        base_url=BASE,
        timeout=15,
        transport=httpx.HTTPTransport(local_address="127.0.0.2"),
    ) as other:
        guesser = NewDevice(other, "Guesser")
        statuses = [guesser.redeem("ABCD-EFGH-JKMN").status_code for _ in range(7)]
    check(
        "link codes: 5 tries per address, then 429",
        statuses == [401] * 5 + [429] * 2,
        str(statuses),
    )


if __name__ == "__main__":
    sys.exit(main())
