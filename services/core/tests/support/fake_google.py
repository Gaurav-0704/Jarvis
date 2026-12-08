"""A fake Google (OAuth token endpoint + Gmail API) for tests.

It sits *below* the egress checks: tests build the client with
``egress.client(Purpose.GOOGLE, transport=MockTransport(fake.handle))``, so
every request still goes through the real URL and redirect checks. Shapes
follow Google's documented responses (recorded from the API reference, no
live calls). Nothing here reaches the network.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs

import httpx2

from jarvis_core.google.client import GMAIL_READONLY, GoogleClient
from jarvis_guardian import egress

ACCOUNT = "owner@example.com"


def b64(text: str) -> str:
    """Gmail's base64url body encoding."""
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def gmail_message(
    gmail_id: str,
    *,
    html: str | None = None,
    plain: str | None = None,
    sender: str = "Power Co <billing@power.example>",
    subject: str = "Your bill",
    ms: int = 1_764_806_400_000,  # 2025-12-04T00:00:00Z
    attachment: bool = False,
    message_id: str | None = None,
    labels: tuple[str, ...] = (),
) -> dict[str, Any]:
    """A ``format=full`` message as Gmail returns it."""
    parts: list[dict[str, Any]] = []
    if plain is not None:
        parts.append({"mimeType": "text/plain", "body": {"data": b64(plain)}})
    if html is not None:
        parts.append(
            {
                "mimeType": "text/html",
                "headers": [
                    {"name": "Content-Type", "value": "text/html; charset=UTF-8"}
                ],
                "body": {"data": b64(html)},
            }
        )
    if attachment:
        parts.append(
            {
                "mimeType": "text/plain",
                "filename": "notes.txt",
                "body": {"attachmentId": "att1", "data": b64("ATTACHMENT SECRET")},
            }
        )
    return {
        "id": gmail_id,
        "threadId": "f" + gmail_id,
        "labelIds": ["INBOX", *labels],
        "internalDate": str(ms),
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
                *([{"name": "Message-ID", "value": message_id}] if message_id else []),
            ],
            "parts": parts,
        },
    }


@dataclass
class FakeGoogle:
    """Scripted Google. ``requests`` records (method, url-without-query)."""

    scope: str = GMAIL_READONLY
    give_refresh_token: bool = True
    account: str = ACCOUNT
    history_id: int = 1000
    refresh_fails: bool = False
    revoke_ok: bool = True
    history_expired: bool = False
    history_fails: bool = False  # /history answers 503
    history_page_size: int | None = None  # page /history like Gmail does
    history_rest: list[dict[str, Any]] = field(default_factory=list)
    token_unavailable: bool = False  # a refresh answers 503
    messages: dict[str, dict[str, Any]] = field(default_factory=dict)
    inbox: list[str] = field(default_factory=list)  # newest first
    added_since: list[str] = field(default_factory=list)  # for /history
    # Label changes since the first sync, for /history: (id, labels added).
    labels_added: list[tuple[str, list[str]]] = field(default_factory=list)
    codes: set[str] = field(default_factory=lambda: {"4/good-code-123"})
    requests: list[tuple[str, str]] = field(default_factory=list)
    token_forms: list[dict[str, str]] = field(default_factory=list)
    revoked: list[str] = field(default_factory=list)
    on_request: Callable[[httpx2.Request], None] | None = None
    failing: set[str] = field(default_factory=set)  # message ids answering 503
    # Writes (slice 4): what the executor created.
    drafts: dict[str, dict[str, Any]] = field(default_factory=dict)
    calendars: list[dict[str, Any]] = field(default_factory=list)
    events: dict[str, dict[str, Any]] = field(default_factory=dict)
    event_params: list[dict[str, str]] = field(default_factory=list)
    issued: int = 0

    def move_to_inbox(self, message: dict[str, Any]) -> None:
        """A message already in the mailbox (archived, spam) moved to INBOX."""
        self.messages[message["id"]] = message
        self.inbox.insert(0, message["id"])
        self.labels_added.append((message["id"], ["INBOX"]))

    def add(self, message: dict[str, Any], *, new: bool = False) -> None:
        """Put a message in the inbox (``new``: arrived after the first sync)."""
        self.messages[message["id"]] = message
        self.inbox.insert(0, message["id"])
        if new:
            self.added_since.append(message["id"])

    def writer(self) -> Any:
        """The executor's writer over the egress write checks, this fake below."""
        from jarvis_executor.google_write import GoogleWriter

        transport = httpx2.MockTransport(self.handle)
        return GoogleWriter(
            factory=lambda: egress.client(
                egress.Purpose.GOOGLE_WRITE, transport=transport
            )
        )

    def client(self) -> GoogleClient:
        """A real client over the egress checks, with this fake below them."""
        transport = httpx2.MockTransport(self.handle)
        return GoogleClient(
            factory=lambda: egress.client(egress.Purpose.GOOGLE, transport=transport)
        )

    # --- the fake server ------------------------------------------------------------

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        url = request.url
        self.requests.append((request.method, f"{url.host}{url.path}"))
        if self.on_request is not None:
            self.on_request(request)
        if url.host == "oauth2.googleapis.com" and url.path == "/token":
            return self._token(request)
        if url.host == "oauth2.googleapis.com" and url.path == "/revoke":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.revoked.append(form.get("token", ""))
            return httpx2.Response(200 if self.revoke_ok else 503)
        if url.host == "gmail.googleapis.com" and "/drafts" in url.path:
            return self._drafts(request)
        if url.host == "gmail.googleapis.com":
            return self._gmail(request)
        if url.host == "www.googleapis.com" and url.path.startswith("/calendar/v3"):
            return self._calendar(request)
        return httpx2.Response(404)

    def _drafts(self, request: httpx2.Request) -> httpx2.Response:
        import base64 as b64mod
        import email

        if request.method == "GET":
            wanted = dict(request.url.params).get("q", "").removeprefix("rfc822msgid:")
            hits = [
                {"id": i}
                for i, d in self.drafts.items()
                if d["mime"]["Message-ID"] == wanted
            ]
            return httpx2.Response(200, json={"drafts": hits} if hits else {})
        body = json.loads(request.content)
        raw = b64mod.urlsafe_b64decode(body["message"]["raw"])
        draft_id = f"r{len(self.drafts) + 1}"
        self.drafts[draft_id] = {
            "mime": email.message_from_bytes(raw),
            "thread": body["message"].get("threadId"),
        }
        return httpx2.Response(200, json={"id": draft_id})

    def _calendar(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if request.method == "POST" and path == "/calendar/v3/calendars":
            body = json.loads(request.content)
            cal = {"id": f"cal{len(self.calendars) + 1}@group.calendar.google.com"}
            self.calendars.append(body | cal)
            return httpx2.Response(200, json=cal)
        if request.method == "POST" and path.endswith("/events"):
            self.event_params.append(dict(request.url.params))
            body = json.loads(request.content)
            if body["id"] in self.events:
                return httpx2.Response(409)
            self.events[body["id"]] = body
            return httpx2.Response(200, json={"id": body["id"]})
        if request.method == "GET" and "/events/" in path:
            event = self.events.get(path.rsplit("/", 1)[1])
            return httpx2.Response(200, json=event) if event else httpx2.Response(404)
        return httpx2.Response(404)

    def _token(self, request: httpx2.Request) -> httpx2.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.token_forms.append(form)
        grant = form.get("grant_type")
        if grant == "authorization_code":
            if form.get("code") not in self.codes:
                return httpx2.Response(400, json={"error": "invalid_grant"})
            self.codes.discard(form["code"])
        elif grant == "refresh_token":
            if self.refresh_fails:
                return httpx2.Response(400, json={"error": "invalid_grant"})
            if self.token_unavailable:
                return httpx2.Response(503)
        else:
            return httpx2.Response(400, json={"error": "unsupported_grant_type"})
        self.issued += 1
        body: dict[str, Any] = {
            "access_token": f"ya29.access-{self.issued}",
            "expires_in": 3599,
            "scope": self.scope,
            "token_type": "Bearer",
        }
        if grant == "authorization_code" and self.give_refresh_token:
            body["refresh_token"] = "1//refresh-token-abc"  # noqa: S105 - fake
        return httpx2.Response(200, json=body)

    def _history_page(self, records: list[dict[str, Any]]) -> httpx2.Response:
        size = self.history_page_size or len(records) or 1
        body: dict[str, Any] = {
            "history": records[:size],
            "historyId": str(self.history_id),
        }
        self.history_rest = records[size:]
        if self.history_rest:
            body["nextPageToken"] = "next"
        return httpx2.Response(200, json=body)

    def _gmail(self, request: httpx2.Request) -> httpx2.Response:
        if not request.headers.get("authorization", "").startswith("Bearer ya29."):
            return httpx2.Response(401)
        path = request.url.path.removeprefix("/gmail/v1/users/me")
        params = dict(request.url.params)
        if path == "/profile":
            return httpx2.Response(
                200,
                json={"emailAddress": self.account, "historyId": str(self.history_id)},
            )
        if path == "/messages":
            limit = int(params.get("maxResults", 100))
            ids = self.inbox[:limit]
            return httpx2.Response(
                200, json={"messages": [{"id": i, "threadId": "f" + i} for i in ids]}
            )
        if path == "/history":
            if self.history_expired:
                return httpx2.Response(404)
            if self.history_fails:
                return httpx2.Response(503)
            if "pageToken" in params:
                return self._history_page(self.history_rest)
            # Gmail answers only the history types asked for.
            types = set(request.url.params.get_list("historyTypes"))
            added: list[dict[str, Any]] = []
            if "messageAdded" in types:
                added += [
                    {"messagesAdded": [{"message": {"id": i, "labelIds": ["INBOX"]}}]}
                    for i in self.added_since
                ]
                self.added_since = []
            if "labelAdded" in types:
                added += [
                    {
                        "labelsAdded": [
                            {
                                "message": {
                                    "id": i,
                                    "labelIds": list(dict.fromkeys(["INBOX", *labels])),
                                },
                                "labelIds": labels,
                            }
                        ]
                    }
                    for i, labels in self.labels_added
                ]
                self.labels_added = []
            self.history_id += 1
            return self._history_page(added)
        if path.startswith("/messages/"):
            if path.rsplit("/", 1)[1] in self.failing:
                return httpx2.Response(503)
            message = self.messages.get(path.rsplit("/", 1)[1])
            if message is None:
                return httpx2.Response(404)
            return httpx2.Response(200, content=json.dumps(message).encode())
        return httpx2.Response(404)
