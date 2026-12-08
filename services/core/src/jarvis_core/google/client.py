"""A small first-party client for Google's OAuth token endpoint and the Gmail
REST API, read-only (rule 12: no third-party client libraries).

Every call goes through :func:`jarvis_guardian.egress.client` with the
``google`` purpose. Errors never carry a token, a code or a response body:
:class:`GoogleAuthError` means the grant is gone (revoked, expired or
refused) and the owner must reconnect; :class:`GoogleError` is anything else
(retry later).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from jarvis_guardian import egress

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - a URL
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
# The only scope this system ever asks for (CLAUDE.md rule 3).
GMAIL_READONLY = "https://www.googleapis.com/auth/gmail.readonly"

# A Gmail message or thread id: lower-case hex, as long as its column at most.
GMAIL_ID = re.compile(r"[0-9a-f]{1,32}")
_HISTORY_ID = re.compile(r"[0-9]{1,30}")
_PAGE_TOKEN = re.compile(r"[A-Za-z0-9_\-.~]{1,512}")


class GoogleError(RuntimeError):
    """A Google call failed in a way a later retry may fix."""


class GoogleAuthError(GoogleError):
    """Google no longer accepts the grant: the owner must reconnect."""


class MessageGoneError(GoogleError):
    """The message no longer exists (deleted after it showed in history):
    retrying won't bring it back (#189)."""


class HistoryExpiredError(GoogleError):
    """The stored history id is too old, or more mail arrived than one pass
    takes: a bounded full sync is needed (newest first)."""


@dataclass(frozen=True)
class Tokens:
    """A token response. ``refresh_token`` is absent on refreshes."""

    access_token: str
    expires_in: int
    scope: str
    refresh_token: str | None


def auth_url(
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    scope: str = GMAIL_READONLY,
) -> str:
    """The browser URL that asks the owner for exactly ``scope`` (read-only
    Gmail, plus drafts and the assistant's calendar if the owner enabled
    them, slice 4).

    ``prompt=consent`` with ``access_type=offline`` returns a refresh token.
    ``include_granted_scopes`` is never set, so a grant can't silently carry
    scopes from an earlier consent.
    """
    query = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": scope,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{AUTH_URL}?{query}"


Factory = Callable[[], Any]  # returns an egress client (tests: a mock one)


def _default_factory() -> Any:
    return egress.client(egress.Purpose.GOOGLE, timeout=20.0)


class GoogleClient:
    """Token endpoint and Gmail read calls. Stateless; pass tokens in."""

    def __init__(self, factory: Factory | None = None) -> None:
        self._factory = factory or _default_factory

    # --- OAuth ---------------------------------------------------------------------

    def _token_call(self, form: dict[str, str]) -> Tokens:
        try:
            with self._factory() as http:
                response = http.post(TOKEN_URL, data=form)
        except egress.HTTPError:
            raise GoogleError("token endpoint unreachable") from None
        data = _json(response)
        if response.status_code in (400, 401) and data.get("error") in {
            "invalid_grant",
            "unauthorized_client",
            "invalid_client",
        }:
            raise GoogleAuthError("google refused the grant")
        if response.status_code != 200:
            raise GoogleError(f"token endpoint returned {response.status_code}")
        access = data.get("access_token")
        expires = data.get("expires_in")
        scope = data.get("scope")
        refresh = data.get("refresh_token")
        if (
            not isinstance(access, str)
            or not access
            or not isinstance(expires, int)
            or not isinstance(scope, str)
            or (refresh is not None and not isinstance(refresh, str))
        ):
            raise GoogleError("malformed token response")
        return Tokens(access, expires, scope, refresh)

    def exchange(
        self,
        *,
        code: str,
        verifier: str,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
    ) -> Tokens:
        """Trade an authorization code (with its PKCE verifier) for tokens."""
        return self._token_call(
            {
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
            }
        )

    def refresh(
        self, *, refresh_token: str, client_id: str, client_secret: str
    ) -> Tokens:
        """A fresh access token from the refresh token."""
        return self._token_call(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
                "client_secret": client_secret,
            }
        )

    def revoke(self, token: str) -> bool:
        """Ask Google to revoke the grant. True if Google confirmed it (or the
        token was already invalid)."""
        try:
            with self._factory() as http:
                response = http.post(REVOKE_URL, data={"token": token})
        except egress.HTTPError:
            return False
        if response.status_code == 200:
            return True
        return response.status_code == 400 and _json(response).get("error") in {
            "invalid_token",
            "invalid_grant",
        }

    # --- Gmail ---------------------------------------------------------------------

    def _get(self, access_token: str, path: str, params: dict[str, Any]) -> Any:
        try:
            with self._factory() as http:
                response = http.get(
                    f"{GMAIL}{path}",
                    params=params,
                    headers={"Authorization": f"Bearer {access_token}"},
                )
        except egress.HTTPError:
            raise GoogleError("gmail unreachable") from None
        if response.status_code == 401:
            raise GoogleAuthError("gmail refused the access token")
        if response.status_code == 403:
            reasons = {
                str(e.get("reason", ""))
                for e in (_json(response).get("error") or {}).get("errors") or []
                if isinstance(e, dict)
            }
            if reasons & {"rateLimitExceeded", "userRateLimitExceeded"}:
                raise GoogleError("gmail rate limit")  # retry later
            # Scope removed by the owner in their Google account, or API off.
            raise GoogleAuthError("gmail refused the request")
        if response.status_code == 404 and path == "/history":
            raise HistoryExpiredError("history id too old")
        if response.status_code == 404 and path.startswith("/messages/"):
            raise MessageGoneError("message deleted")
        if response.status_code != 200:
            raise GoogleError(f"gmail returned {response.status_code}")
        return _json(response)

    def profile(self, access_token: str) -> tuple[str, str]:
        """(account address, current history id)."""
        data = self._get(access_token, "/profile", {})
        email = data.get("emailAddress")
        history = str(data.get("historyId", ""))
        if not isinstance(email, str) or "@" not in email or len(email) > 320:
            raise GoogleError("malformed profile")
        if not _HISTORY_ID.fullmatch(history):
            raise GoogleError("malformed history id")
        return email, history

    def list_inbox(
        self, access_token: str, *, newer_than_days: int, limit: int
    ) -> list[str]:
        """Ids of INBOX messages from the last ``newer_than_days`` days, newest
        first, at most ``limit``."""
        ids: list[str] = []
        token: str | None = None
        while len(ids) < limit:
            params: dict[str, Any] = {
                "labelIds": "INBOX",
                "q": f"newer_than:{newer_than_days}d",
                "maxResults": min(100, limit - len(ids)),
            }
            if token:
                params["pageToken"] = token
            data = self._get(access_token, "/messages", params)
            ids += [_gmail_id(m.get("id")) for m in data.get("messages") or []]
            token = _page_token(data.get("nextPageToken"))
            if token is None:
                break
        return list(dict.fromkeys(ids))[:limit]

    def history(
        self, access_token: str, *, start: str, limit: int
    ) -> tuple[list[str], str]:
        """(ids of messages added to INBOX since ``start``, new history id).

        Both new mail and mail moved into INBOX (out of Spam or the archive:
        a label added, #188) count."""
        ids: list[str] = []
        latest = start
        token: str | None = None
        for _ in range(50):  # bounded paging
            params: dict[str, Any] = {
                "startHistoryId": start,
                "historyTypes": ["messageAdded", "labelAdded"],
                "labelId": "INBOX",
                "maxResults": 500,
            }
            if token:
                params["pageToken"] = token
            data = self._get(access_token, "/history", params)
            for record in data.get("history") or []:
                for added in record.get("messagesAdded") or []:
                    message = added.get("message") or {}
                    if "INBOX" in (message.get("labelIds") or []):
                        ids.append(_gmail_id(message.get("id")))
                for change in record.get("labelsAdded") or []:
                    if "INBOX" in (change.get("labelIds") or []):
                        message = change.get("message") or {}
                        ids.append(_gmail_id(message.get("id")))
            new = str(data.get("historyId", latest))
            if _HISTORY_ID.fullmatch(new) and int(new) > int(latest):
                latest = new
            token = _page_token(data.get("nextPageToken"))
            if token is None or len(set(ids)) >= limit:  # an id may repeat
                break
        if token is not None or len(set(ids)) > limit:
            # Truncated: the response's historyId is the mailbox's current one,
            # so storing it would skip what wasn't fetched (review finding 1).
            raise HistoryExpiredError("more changes than one pass takes")
        return list(dict.fromkeys(ids)), latest

    def labels(self, access_token: str, gmail_id: str) -> list[str]:
        """A message's label ids only (``format=minimal``: no headers, no
        body), for the one-time Promotions/Social check (#350)."""
        data = self._get(
            access_token, f"/messages/{_gmail_id(gmail_id)}", {"format": "minimal"}
        )
        if not isinstance(data, dict):
            raise GoogleError("malformed message")
        # Gmail leaves an empty repeated field out: no labelIds = no labels.
        labels = data.get("labelIds", [])
        if not isinstance(labels, list) or not all(isinstance(x, str) for x in labels):
            raise GoogleError("malformed message")
        return [str(x) for x in labels]

    def message(self, access_token: str, gmail_id: str) -> dict[str, Any]:
        """One message, ``format=full``."""
        data = self._get(
            access_token, f"/messages/{_gmail_id(gmail_id)}", {"format": "full"}
        )
        if not isinstance(data, dict):
            raise GoogleError("malformed message")
        return data


def _json(response: egress.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _gmail_id(value: object) -> str:
    if not isinstance(value, str) or not GMAIL_ID.fullmatch(value):
        raise GoogleError("malformed message id")
    return value


def _page_token(value: object) -> str | None:
    if isinstance(value, str) and _PAGE_TOKEN.fullmatch(value):
        return value
    return None


def iter_parts(payload: dict[str, Any], depth: int = 0) -> Iterator[dict[str, Any]]:
    """Every MIME part of a message payload, depth-first (bounded)."""
    if depth > 20:
        return
    yield payload
    for part in payload.get("parts") or []:
        if isinstance(part, dict):
            yield from iter_parts(part, depth + 1)
