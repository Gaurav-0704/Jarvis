"""Google writes the executor makes: Gmail drafts and events on the
assistant's own calendar (ADR 0022 D6). Nothing here sends mail.

Every request goes through the ``google_write`` egress purpose, which
allowlists host, method **and path**: Gmail draft create/list and calendar
create/event insert/event get. ``drafts/send`` and ``messages/send`` are
refused by the transport even though the compose scope would let Google
accept them (a repo test also keeps "send" out of this module's paths).

Exactly once (ADR 0022 D4): drafts carry a ``Message-ID`` derived from the
approval, found again with an ``rfc822msgid:`` search after a crash; events
get an id derived from the approval, so a retry is "already exists".
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import Callable
from email.message import EmailMessage
from typing import Any
from urllib.parse import quote

from jarvis_core.actions import CalendarEventDraft, EmailDraft
from jarvis_guardian import egress

GMAIL_DRAFTS = "https://gmail.googleapis.com/gmail/v1/users/me/drafts"
CALENDARS = "https://www.googleapis.com/calendar/v3/calendars"

Factory = Callable[[], Any]


class WriteError(RuntimeError):
    """A Google write failed. ``code`` is a short code (no response text)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _default_factory() -> Any:
    return egress.client(egress.Purpose.GOOGLE_WRITE, timeout=20.0)


def message_id(approval_id: uuid.UUID) -> str:
    """The draft's Message-ID: derived from the approval (exactly once)."""
    return f"<{approval_id.hex}@approval.jarvis.invalid>"


def event_id(approval_id: uuid.UUID) -> str:
    """A Calendar event id (base32hex) derived from the approval."""
    return approval_id.hex


class GoogleWriter:
    """Stateless; pass the access token in."""

    def __init__(self, factory: Factory | None = None) -> None:
        self._factory = factory or _default_factory

    def _call(
        self,
        method: str,
        url: str,
        token: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        try:
            with self._factory() as http:
                response = http.request(
                    method,
                    url,
                    json=json,
                    params=params,
                    headers={"Authorization": f"Bearer {token}"},
                )
        except egress.HTTPError:
            raise WriteError("unreachable") from None
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code in (401, 403):
            raise WriteError("google_refused")
        return response.status_code, data if isinstance(data, dict) else {}

    # --- drafts --------------------------------------------------------------------

    def find_draft(self, token: str, approval_id: uuid.UUID) -> str | None:
        """The draft made for this approval, if a previous try made one."""
        status, data = self._call(
            "GET",
            GMAIL_DRAFTS,
            token,
            params={"q": f"rfc822msgid:{message_id(approval_id)}"},
        )
        if status != 200:
            raise WriteError(f"http_{status}")
        drafts = data.get("drafts") or []
        first = drafts[0] if drafts and isinstance(drafts[0], dict) else {}
        found = first.get("id")
        return found if isinstance(found, str) else None

    def create_draft(
        self, token: str, approval_id: uuid.UUID, draft: EmailDraft
    ) -> str:
        """Create the draft (or adopt the one a crashed try made)."""
        existing = self.find_draft(token, approval_id)
        if existing is not None:
            return existing
        mime = EmailMessage()
        mime["To"] = draft.to
        mime["Subject"] = draft.subject
        mime["Message-ID"] = message_id(approval_id)
        # The marker ADR 0022 D4 names; the Message-ID above is what a retry
        # searches for (rfc822msgid:).
        mime["X-Jarvis-Approval"] = approval_id.hex
        if draft.in_reply_to:
            mime["In-Reply-To"] = draft.in_reply_to
            mime["References"] = draft.in_reply_to
        mime.set_content(draft.body)
        raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()
        message: dict[str, Any] = {"raw": raw}
        if draft.thread_id:
            message["threadId"] = draft.thread_id
        status, data = self._call(
            "POST", GMAIL_DRAFTS, token, json={"message": message}
        )
        draft_id = data.get("id")
        if status != 200 or not isinstance(draft_id, str):
            raise WriteError(f"http_{status}")
        return draft_id

    # --- the assistant's calendar --------------------------------------------------

    def create_calendar(self, token: str, *, name: str, time_zone: str) -> str:
        """Create the assistant's own calendar (once per connection)."""
        status, data = self._call(
            "POST", CALENDARS, token, json={"summary": name, "timeZone": time_zone}
        )
        calendar_id = data.get("id")
        if status != 200 or not isinstance(calendar_id, str):
            raise WriteError(f"http_{status}")
        return calendar_id

    def create_event(
        self,
        token: str,
        calendar_id: str,
        approval_id: uuid.UUID,
        event: CalendarEventDraft,
    ) -> str:
        """Insert the event: no attendees, ``sendUpdates=none``, guests can't
        invite others, id derived from the approval (a retry finds it already
        there)."""
        base = f"{CALENDARS}/{quote(calendar_id, safe='')}/events"
        body = {
            "id": event_id(approval_id),
            "summary": event.title,
            "start": {"dateTime": event.start.isoformat(), "timeZone": event.time_zone},
            "end": {"dateTime": event.end.isoformat(), "timeZone": event.time_zone},
            "description": "Added by your assistant after you approved it.",
            # Google defaults this to true: anyone the owner adds later could
            # then invite others to an event the assistant made (#560).
            "guestsCanInviteOthers": False,
        }
        status, data = self._call(
            "POST", base, token, json=body, params={"sendUpdates": "none"}
        )
        if status == 409:  # created by an earlier try
            status, data = self._call("GET", f"{base}/{event_id(approval_id)}", token)
            if status == 200 and data.get("status") == "cancelled":
                # The id was used and the event deleted: never report a
                # cancelled event as created (review round 2).
                raise WriteError("event_cancelled")
        created = data.get("id")
        if status != 200 or not isinstance(created, str):
            raise WriteError(f"http_{status}")
        return created
