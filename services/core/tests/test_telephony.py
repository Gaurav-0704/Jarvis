"""The telephony adapters (Phase 8, ADR 0038), under the real egress checks.

There is no Twilio number yet (owner step at the gate): the Twilio adapter is
exercised against a mock transport *below* the telephony egress purpose, so
the host, method and path allowlist still applies.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs

import httpx2
import pytest
from pydantic import SecretStr

from jarvis_core.settings import Settings
from jarvis_executor.telephony import (
    FAKE,
    FakeTelephony,
    TelephonyError,
    TwilioTelephony,
    from_settings,
    twiml,
)
from jarvis_guardian import egress

ACCOUNT = "AC" + "a" * 32
KEY = "SK" + "b" * 32
CALL = "CA" + "c" * 32


def _twilio(handler: Any) -> TwilioTelephony:
    transport = httpx2.MockTransport(handler)
    return TwilioTelephony(
        ACCOUNT,
        KEY,
        "secret-value",
        "+15550100000",
        factory=lambda: egress.client(egress.Purpose.TELEPHONY, transport=transport),
    )


def test_twilio_creates_one_call_with_inline_words() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(201, json={"sid": CALL})

    assert _twilio(handler).place_call("+15550101234", "Hello & <there>") == CALL
    (request,) = seen
    assert request.method == "POST"
    assert request.url.path == f"/2010-04-01/Accounts/{ACCOUNT}/Calls.json"
    form = parse_qs(request.content.decode())
    assert form["To"] == ["+15550101234"]
    assert form["From"] == ["+15550100000"]
    # Fixed words, escaped; no keypad, no URL for Twilio to fetch.
    script = form["Twiml"][0]
    assert "Hello &amp; &lt;there&gt;" in script
    assert (
        "<Gather" not in script and "Url" not in form and "StatusCallback" not in form
    )
    assert request.headers["authorization"].startswith("Basic ")


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (401, {}, "http_401"),
        (201, {"sid": "nope"}, "bad_response"),
        (500, {}, "http_500"),
    ],
)
def test_twilio_errors_are_codes(status: int, body: dict[str, str], code: str) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json=body)

    with pytest.raises(TelephonyError) as caught:
        _twilio(handler).place_call("+15550101234", "x")
    assert caught.value.code == code


def test_twilio_refuses_a_number_that_is_not_e164() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:  # pragma: no cover
        raise AssertionError("no request may be made")

    with pytest.raises(TelephonyError, match="bad_number"):
        _twilio(handler).place_call("5550101234", "x")


def test_the_egress_purpose_refuses_sms_below_the_adapter() -> None:
    """Even a client built for the purpose can't reach the SMS endpoint."""

    def handler(request: httpx2.Request) -> httpx2.Response:  # pragma: no cover
        raise AssertionError("the transport must not be reached")

    transport = httpx2.MockTransport(handler)
    with (
        egress.client(egress.Purpose.TELEPHONY, transport=transport) as http,
        pytest.raises(egress.EgressBlockedError),
    ):
        http.post(f"https://api.twilio.com/2010-04-01/Accounts/{ACCOUNT}/Messages.json")


@pytest.mark.parametrize(
    "update",
    [
        {"telephony_provider": "twilio"},  # nothing else set
        {"telephony_provider": "twilio", "twilio_account_sid": "AC123"},
        {"telephony_provider": None},
    ],
)
def test_incomplete_settings_are_not_configured(update: dict[str, Any]) -> None:
    with pytest.raises(TelephonyError, match="not_configured"):
        from_settings(Settings().model_copy(update=update))


def test_complete_settings_build_the_adapters() -> None:
    assert from_settings(Settings(telephony_provider="fake")) is FAKE
    twilio = Settings(
        telephony_provider="twilio",
        twilio_account_sid=ACCOUNT,
        twilio_api_key_sid=KEY,
        twilio_api_key_secret=SecretStr("s"),
        twilio_from_number="+15550100000",
    )
    assert isinstance(from_settings(twilio), TwilioTelephony)


def test_the_fake_records_and_can_fail() -> None:
    phone = FakeTelephony()
    assert phone.place_call("+15550101234", "hi").startswith("FAKE")
    assert phone.calls == [("+15550101234", "hi")]
    with pytest.raises(TelephonyError, match="bad_number"):
        phone.place_call("not a number", "hi")
    with pytest.raises(TelephonyError, match="busy"):
        FakeTelephony(fail_with="busy").place_call("+15550101234", "hi")


def test_twiml_says_it_twice_and_nothing_else() -> None:
    script = twiml("Alert.")
    assert script.count("<Say") == 2
    assert "<Gather" not in script and "<Dial" not in script and "<Play" not in script
