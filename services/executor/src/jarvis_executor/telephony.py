"""Telephony for the owner's emergency calls (Phase 8, ADR 0038).
**Protected path.**

One provider behind :class:`Telephony`. The words are fixed text from
``jarvis_core.actions.SPOKEN_TEXT`` (or a spoken code the executor made), sent
inline as TwiML ``<Say>``: no ``<Gather>`` (no keypad), no URL for the
provider to fetch, and no status callback, because the laptop host has no
public endpoint (rule 13). Status is read by polling, through the
``telephony`` egress purpose, which allows exactly "create a call" and "read
one call".

The fake provider (CI, evals, smoke; ``JARVIS_TELEPHONY_PROVIDER=fake``)
records calls in memory and places none. There is no Twilio number yet (the
owner's step at the Phase 8 gate).
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from xml.sax.saxutils import escape

from jarvis_core.settings import Settings
from jarvis_guardian import egress

E164 = re.compile(r"\+[1-9][0-9]{6,14}")
_ACCOUNT = re.compile(r"AC[0-9a-f]{32}")
_KEY = re.compile(r"SK[0-9a-f]{32}")
_CALL = re.compile(r"CA[0-9a-f]{32}")
API = "https://api.twilio.com/2010-04-01/Accounts"


class TelephonyError(RuntimeError):
    """A call couldn't be placed. ``code`` is a short code (no provider text)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Telephony(Protocol):
    """Place one call that says ``text``; return the provider's call id."""

    def place_call(self, to: str, text: str) -> str: ...


def twiml(text: str) -> str:
    """The call's script: say the text, twice, then hang up."""
    said = escape(text)
    return (
        f'<Response><Say voice="alice">{said}</Say><Pause length="1"/>'
        f'<Say voice="alice">{said}</Say></Response>'
    )


@dataclass
class FakeTelephony:
    """Records calls instead of placing them. Thread-safe."""

    calls: list[tuple[str, str]] = field(default_factory=list)
    fail_with: str | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def place_call(self, to: str, text: str) -> str:
        if not E164.fullmatch(to):
            raise TelephonyError("bad_number")
        if self.fail_with:
            raise TelephonyError(self.fail_with)
        with self._lock:
            self.calls.append((to, text))
            return f"FAKE{len(self.calls):030d}"


# The process-wide fake, so smoke and evals can see what was "called".
FAKE = FakeTelephony()


class TwilioTelephony:
    """Twilio's REST API, with an API key (decision D6), through egress."""

    def __init__(
        self,
        account_sid: str,
        key_sid: str,
        key_secret: str,
        from_number: str,
        factory: Callable[[], Any] | None = None,
    ) -> None:
        if not (
            _ACCOUNT.fullmatch(account_sid)
            and _KEY.fullmatch(key_sid)
            and key_secret
            and E164.fullmatch(from_number)
        ):
            raise TelephonyError("not_configured")
        self._account = account_sid
        self._auth = (key_sid, key_secret)
        self._from = from_number
        self._factory = factory or (
            lambda: egress.client(egress.Purpose.TELEPHONY, timeout=20.0)
        )

    def place_call(self, to: str, text: str) -> str:
        if not E164.fullmatch(to):
            raise TelephonyError("bad_number")
        try:
            with self._factory() as http:
                response = http.post(
                    f"{API}/{self._account}/Calls.json",
                    data={"To": to, "From": self._from, "Twiml": twiml(text)},
                    auth=self._auth,
                )
        except egress.HTTPError:
            raise TelephonyError("unreachable") from None
        if response.status_code not in (200, 201):
            raise TelephonyError(f"http_{response.status_code}")
        try:
            sid = str(response.json().get("sid", ""))
        except ValueError:
            raise TelephonyError("bad_response") from None
        if not _CALL.fullmatch(sid):
            raise TelephonyError("bad_response")
        return sid


def from_settings(settings: Settings) -> Telephony:
    """The configured provider. Unset or incomplete: ``not_configured``."""
    if settings.telephony_provider == "fake":
        return FAKE
    if settings.telephony_provider == "twilio":
        secret = settings.twilio_api_key_secret
        return TwilioTelephony(
            settings.twilio_account_sid or "",
            settings.twilio_api_key_sid or "",
            secret.get_secret_value() if secret else "",
            settings.twilio_from_number or "",
        )
    raise TelephonyError("not_configured")
