"""Data-loss filter tests (issue #10).

Card numbers are the networks' published test numbers; the IBAN is the
standard documentation example. None are real accounts.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import pytest

from jarvis_guardian.dlp import (
    Ref,
    aba_valid,
    iban_length,
    iban_valid,
    luhn_valid,
    marker,
    redact,
    redact_obj,
    redact_text,
)


@pytest.mark.parametrize(
    ("text", "secret", "kind"),
    [
        ("card 4111 1111 1111 1111 exp 12/29", "4111 1111 1111 1111", "CARD"),
        ("card: 4111-1111-1111-1111", "4111-1111-1111-1111", "CARD"),
        ("pay with 5555555555554444 now", "5555555555554444", "CARD"),
        ("amex 378282246310005", "378282246310005", "CARD"),
        (
            "IBAN GB82 WEST 1234 5698 7654 32 please",
            "GB82 WEST 1234 5698 7654 32",
            "IBAN",
        ),
        ("iban:DE89370400440532013000", "DE89370400440532013000", "IBAN"),
        ("my SSN is 123-45-6789.", "123-45-6789", "SSN"),
        ("ssn: 123456789", "123456789", "SSN"),
        ("Account number: 0012 3456 7890", "0012 3456 7890", "ACCOUNT"),
        ("acct # 98765432", "98765432", "ACCOUNT"),
        ("routing 021000021", "021000021", "ACCOUNT"),
        ("Your verification code is 482913", "482913", "OTP"),
        ("OTP: 1234", "1234", "OTP"),
        ("Use one-time passcode 99881 to sign in", "99881", "OTP"),
        ("773311 is your login code", "773311", "OTP"),
        ("password: hunter2!", "hunter2!", "PASSWORD"),
        ("the password is CorrectHorse9", "CorrectHorse9", "PASSWORD"),
        ('{"passcode": "s3cr3t-pass"}', "s3cr3t-pass", "PASSWORD"),
        ("PIN = 4321", "4321", "PASSWORD"),
        (
            "my code 5KNR-NDM5-KBS9-7PXA-6RDB",
            "5KNR-NDM5-KBS9-7PXA-6RDB",
            "RECOVERY_CODE",
        ),
        ("use 5knr ndm5 kbs9 7pxa 6rdb", "5knr ndm5 kbs9 7pxa 6rdb", "RECOVERY_CODE"),
        ("5KNRNDM5KBS97PXA6RDB", "5KNRNDM5KBS97PXA6RDB", "RECOVERY_CODE"),
    ],
)
def test_redacts_sensitive_values(text: str, secret: str, kind: str) -> None:
    result = redact(text)
    assert secret not in result.text
    assert marker(kind) in result.text
    assert any(f.kind == kind for f in result.findings)


def test_keyword_is_kept() -> None:
    assert redact_text("password: hunter2!") == f"password: {marker('PASSWORD')}"


def test_findings_point_at_original_text() -> None:
    text = "card 4111 1111 1111 1111 and otp 123456"
    result = redact(text)
    spans = {text[f.start : f.end] for f in result.findings}
    assert spans == {"4111 1111 1111 1111", "123456"}


def test_multiple_kinds_in_one_text() -> None:
    text = "SSN 123-45-6789, card 4111111111111111, code is 5555"
    out = redact_text(text)
    for leak in ("123-45-6789", "4111111111111111", "5555"):
        assert leak not in out


@pytest.mark.parametrize(
    "text",
    [
        "Meeting on 2026-11-22 at 14:30",
        "Order 4111111111111112 shipped",  # fails Luhn
        "Call +1 415 555 0100 tomorrow",
        "HTTP error code 404 on /health",
        "Room 1234, floor 5",
        "version 1.2.3 released",
        "SSN-like 000-12-3456 is invalid",
        "SSN-like 666-12-3456 is invalid",
        "invoice total 1234.56 USD",
        "timestamp 1732280400 seconds",
        "zip 94107",
        "GB00 WEST 1234 5698 7654 32 bad checksum",
        "task 3f2a9c1e-7b4d-4e8a-9c2b-1d5e6f7a8b9c done",  # a UUID
        "when next week sara says",  # five ordinary words, no digit
    ],
)
def test_no_false_positive(text: str) -> None:
    result = redact(text)
    assert result.text == text, result.findings
    assert not result.redacted


def test_empty_and_plain() -> None:
    assert redact_text("") == ""
    assert redact_text("Buy milk and call Sam") == "Buy milk and call Sam"


def test_already_redacted_is_stable() -> None:
    once = redact_text("password: hunter2! card 4111 1111 1111 1111")
    assert redact_text(once) == once


def test_redact_obj_recurses() -> None:
    value = {
        "note": "otp 123456",
        "items": ["card 4111111111111111", 42, None],
        "nested": {"pw": "password=topsecret"},
    }
    out = redact_obj(value)
    flat = repr(out)
    for leak in ("123456", "4111111111111111", "topsecret"):
        assert leak not in flat
    assert out["items"][1] == 42


def test_luhn() -> None:
    assert luhn_valid("4111111111111111")
    assert not luhn_valid("4111111111111112")


def test_iban() -> None:
    assert iban_valid("GB82 WEST 1234 5698 7654 32")
    assert not iban_valid("GB00 WEST 1234 5698 7654 32")
    assert not iban_valid("GB82")


# --- typed ids ------------------------------------------------------------------

# Real ids that the free-text filter mangles: an "aba" hex prefix reads as a
# routing-number keyword, and this UUID holds a Luhn-valid digit run.
RISKY = [
    "aba63182-8ff2-4b56-96fa-f5a87f44e109",
    "87b72408-1333-4991-8b00-e474cece944e",
]


@pytest.mark.parametrize("uuid", RISKY)
def test_free_text_filter_mangles_some_ids(uuid: str) -> None:
    """Why ids need a type: as free text these are (wrongly) redacted."""
    assert redact_text(f"task:{uuid}") != f"task:{uuid}"


@pytest.mark.parametrize("uuid", RISKY)
def test_refs_pass_through_redact_obj(uuid: str) -> None:
    ref = Ref.of("task", uuid)
    out = redact_obj({"task": ref, "ids": [Ref(uuid)], "nested": {"t": ref}})
    assert out == {"task": f"task:{uuid}", "ids": [uuid], "nested": {"t": ref}}


def test_free_text_next_to_refs_is_still_redacted() -> None:
    """Positive control: the filter still runs on plain strings."""
    card = "4111" + " 1111" * 3
    out = redact_obj({"task": Ref("task:main"), "note": f"card {card}"})
    assert out["task"] == "task:main"
    assert "4111" not in out["note"] and "[REDACTED:CARD]" in out["note"]


@pytest.mark.parametrize(
    "value",
    [
        "thread:main",
        "settings:kill_switch",
        "thread:task:aba63182-8ff2-4b56-96fa-f5a87f44e109",
        "aba63182-8ff2-4b56-96fa-f5a87f44e109",
        "day:2026-11-25",
        "month:2026-11",
    ],
)
def test_ref_accepts_typed_ids(value: str) -> None:
    assert Ref(value) == value


@pytest.mark.parametrize(
    "value",
    [
        "",
        "card:4111111111111111",  # a digit run is not an id
        "otp:482913",
        "ssn:123-45-6789",
        "note:hello world",  # free text
        "Task:ABA63182-8FF2-4B56-96FA-F5A87F44E109",  # not canonical
        "task:aba63182-8ff2-4b56-96fa-f5a87f44e109 card 4111111111111111",
        "to:alex@example.com",
        "task:",
        "a" * 65,
    ],
)
def test_ref_refuses_anything_that_could_hold_a_secret(value: str) -> None:
    with pytest.raises(ValueError, match="typed identifier"):
        Ref(value)


# --- provider request ids --------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["provider_request:req_011CUVt8fGq2LbyF9pKz3", "provider_request:req_ABCdef12"],
)
def test_provider_request_ids_are_refs(value: str) -> None:
    assert Ref(value) == value
    assert redact_obj({"id": Ref(value)}) == {"id": value}


@pytest.mark.parametrize(
    "value",
    [
        "provider_request:req_4111111111111111",  # a card-length digit run
        "provider_request:req_ab123456789cd",  # an SSN-length digit run
        "provider_request:req_Ab1",  # too short
        "provider_request:req_has space here",
        "provider_request:req_semi;colon00",
        "provider_request:abc_011CUVt8fGq2LbyF9pKz3",  # not a req_ id
        "other:req_011CUVt8fGq2LbyF9pKz3",  # mixed case only for this kind
    ],
)
def test_provider_request_refs_refuse_secrets_and_other_shapes(value: str) -> None:
    with pytest.raises(ValueError, match="typed identifier"):
        Ref(value)


def test_or_text_falls_back_to_filtered_text() -> None:
    ok = Ref.or_text("provider_request", "req_011CUVt8fGq2LbyF9pKz3")
    assert isinstance(ok, Ref)
    odd = Ref.or_text("provider_request", "req_4111111111111111")
    assert type(odd) is str  # not a Ref: DLP filters it
    assert "4111111111111111" not in redact_obj({"id": odd})["id"]  # control
    assert Ref.or_text("provider_request", None) is None


# --- one-time tokens in URLs (#165) -------------------------------------------------


_HEX16 = "".join(("7f3c9a1b", "2d4e6f80"))  # a fake token


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (
            "Reset here: https://accounts.example.com/reset?token=tok1tok1tok1tok1tok1",
            "tok1tok1tok1tok1tok1",
        ),
        (
            "https://app.example.com/login/magic?email=a%40b.c&code=839201",
            "839201",
        ),
        (
            "Sign in: https://example.com/auth/magic-link/eyJhbGciOiJIUzI1NiJ9xyz1",
            "eyJhbGciOiJIUzI1NiJ9xyz1",
        ),
        (
            "https://example.com/reset-password/3f9a2b7c-1d4e-4f6a-9b8c-0e1d2c3b4a59",
            "3f9a2b7c-1d4e-4f6a-9b8c-0e1d2c3b4a59",
        ),
        (
            "Verify: https://id.example.org/verify-email?oobCode=AbCdEf123456&lang=en",
            "AbCdEf123456",
        ),
        (
            "https://example.com/cb#access_token=ya29.a0Af_secret_value&expires_in=3599",
            "ya29.a0Af_secret_value",
        ),
        (
            "(https://shop.example/account/confirm?confirmation_token=qwertyuiop12)",
            "qwertyuiop12",
        ),
        ("www.example.com/unlock/AAAAAAAAAAAAAAAAAAAAAAAA", "AAAAAAAAAAAAAAAAAAAAAAAA"),
        (
            "Reset: https://app.example.com/#/reset-password/aaaa1111bbbb2222cc",
            "aaaa1111bbbb2222cc",
        ),
        # #178: the token glued to its keyword in one path segment.
        ("https://example.com/magic-Zq81mXr2Pt5vLw0c", "Zq81mXr2Pt5vLw0c"),
        # Built here so the secret scanner doesn't read a fake key shape.
        ("https://example.com/a/reset_password_" + _HEX16, _HEX16),
        # #178: a percent-encoded link inside a query value.
        (
            "https://example.com/go?continue=https%3A%2F%2Fid.example.org%2Freset"
            "%3Ftoken%3Dtok9tok9tok9tok9&utm=mail",
            "tok9tok9tok9tok9",
        ),
    ],
)
def test_url_tokens_are_redacted_host_kept(text: str, secret: str) -> None:
    result = redact(text)
    assert secret not in result.text
    assert marker("URL_TOKEN") in result.text
    assert {f.kind for f in result.findings} == {"URL_TOKEN"}
    host = text.split("//")[-1].split("/")[0] if "//" in text else "www.example.com"
    assert host in result.text  # provenance: where the link points stays


@pytest.mark.parametrize(
    "text",
    [
        "See https://www.example.com/blog/2026/12/holiday-hours for details",
        "https://shop.example/orders?page=2&sort=newest",
        "Docs: https://docs.example.com/guides/getting-started-with-teams",
        "Track: https://carrier.example/track?tracking_number=1Z999AA10123456784",
        "https://example.com/login",  # a sign-in page, no token
        "https://example.com/verify?lang=en",
        # #178 controls: a keyword glued to words, and an encoded link with
        # no token in it.
        "https://example.com/blog/reset-your-router-in-three-steps",
        "https://example.com/go?continue=https%3A%2F%2Fexample.org%2Fhelp%3Fpage%3D2",
    ],
)
def test_ordinary_urls_are_left_alone(text: str) -> None:
    result = redact(text)
    assert "URL_TOKEN" not in {f.kind for f in result.findings}


def test_url_token_is_one_finding_even_if_it_looks_like_a_card() -> None:
    """Positive control on overlap: the token wins, no double marker."""
    text = "https://example.com/reset?token=4111111111111111"
    result = redact(text)
    assert [f.kind for f in result.findings] == ["URL_TOKEN"]
    assert result.text == "https://example.com/reset?token=" + marker("URL_TOKEN")


def test_redaction_is_stable_on_a_second_pass() -> None:
    """The executor re-runs DLP over text the owner approved (already
    redacted): it must find nothing new (ADR 0022 D5)."""
    once = redact(
        "Reset https://a.example/reset?token=tok1tok1tok1tok1tok1 and card "
        "4111 1111 1111 1111, code is 482913"
    )
    assert once.redacted  # control
    assert redact(once.text).findings == ()


@pytest.mark.parametrize(
    "value",
    [
        "[REDACTEDabcd0123456789secret",
        "[REDACTED:URL_TOKEN]tail0123456789",
        "[REDACTED]x99",
    ],
)
def test_only_the_exact_marker_is_skipped(value: str) -> None:
    """Review round 2: a value that merely starts like a marker is still a
    token (control: the exact marker is skipped above)."""
    text = f"https://a.example/cb?access_token={value}"
    result = redact(text)
    assert value not in result.text
    assert [f.kind for f in result.findings] == ["URL_TOKEN"]


# --- #120: v0 gaps that matter for email -------------------------------------------


@pytest.mark.parametrize(
    ("text", "secret", "kind"),
    [
        # Card numbers split across lines or with other separators.
        ("Card:\n4111 1111\n1111 1111", "1111 1111", "CARD"),
        ("card 4111.1111.1111.1111 on file", "4111.1111.1111.1111", "CARD"),
        ("card 4111/1111/1111/1111", "4111/1111/1111/1111", "CARD"),
        # A code alone on its line, under a line with a code word.
        (
            "Hi Sam,\nUse this to sign in:\n\n  482913\n\nIt expires soon.",
            "482913",
            "OTP",
        ),
        ("Enter\n482 913\nto continue", "482 913", "OTP"),
        # Non-English keywords.
        ("Tu código de verificación es 482913", "482913", "OTP"),
        ("Votre code de vérification : 482913", "482913", "OTP"),
        ("Ihr Bestätigungscode lautet 482913", "482913", "OTP"),
        ("Il tuo codice di verifica è 482913", "482913", "OTP"),
        ("您的验证码是482913\uff0c请勿泄露", "482913", "OTP"),
        ("認証コード\uff1a482913", "482913", "OTP"),
        ("인증번호 [482913]", "482913", "OTP"),
        ("Ваш код подтверждения: 482913", "482913", "OTP"),
        ("contraseña: Hunter2024!", "Hunter2024!", "PASSWORD"),
        ("mot de passe : Soleil2024", "Soleil2024", "PASSWORD"),
        ("Passwort: Sonne2024", "Sonne2024", "PASSWORD"),
        ("密码\uff1aHunter2024", "Hunter2024", "PASSWORD"),
        ("Número de cuenta: 0049 1500 05", "0049 1500 05", "ACCOUNT"),
        ("Kontonummer 12345678", "12345678", "ACCOUNT"),
        ("numéro de compte 98765432", "98765432", "ACCOUNT"),
        # Review of the fix slice: a card at the end of a sentence, after
        # "No." or before a slash; "your code" forms.
        ("My card is 4111 1111 1111 1111.", "4111 1111 1111 1111", "CARD"),
        ("My card is 4111111111111111.", "4111111111111111", "CARD"),
        ("Ref No.4111111111111111 here", "4111111111111111", "CARD"),
        ("card 4111 1111 1111 1111/", "4111 1111 1111 1111", "CARD"),
        # Coordinator review: a card followed by an expiry or a decimal
        # (main redacts these; the first review fix had stopped).
        ("card 4111 1111 1111 1111/12", "4111 1111 1111 1111", "CARD"),
        ("4111111111111111/12/27", "4111111111111111", "CARD"),
        ("4111111111111111.5", "4111111111111111", "CARD"),
        ("Tu código es 482913", "482913", "OTP"),
        ("Ваш код: 482913", "482913", "OTP"),
        ("Your login code\n482913", "482913", "OTP"),
    ],
)
def test_email_gaps_are_redacted(text: str, secret: str, kind: str) -> None:
    result = redact(text)
    assert secret not in result.text, result.text
    assert kind in {f.kind for f in result.findings}


@pytest.mark.parametrize(
    "text",
    [
        "Your order 123456789 ships on 2026-12-08.",  # an order number in a sentence
        "Meeting at 10.30 in room 4.12",
        "Version 1.2.3.4 is out",
        "Call me on 555 0100",
        "Total: 1234\nThanks",  # four digits alone: not a code
        "2026\nA good year",  # a year alone
        "Tracking 1Z999AA10123456784",
        "The código is open source",  # a keyword with no digits
        "IP 192.168.100.200 and 10.0.0.1",
        "Postal code 10115 Berlin",
        # Review of the fix slice: lone numbers that aren't codes, words
        # that also mean "bill" or "postal code", dotted dates.
        "Ship to:\nA-12 Main Road\nNew Delhi\n110001",
        "Total\n100000",
        "El código postal es 28013",
        "código promocional SAVE 2026",
        "conto 12345",
        "Rekening 2026 betaald",
        "03.12.2026 14.30.15",
        "Sent 12/03/2026 09/30/2026",
    ],
)
def test_ordinary_text_is_left_alone(text: str) -> None:
    assert redact(text).findings == ()


def test_account_numbers_without_a_keyword_are_a_known_gap() -> None:
    """Recorded decision (#120): a bare account number without any keyword
    waits for the local redaction model (Phase 4); long digit runs in email
    are mostly order and tracking numbers. Pinned so a change is deliberate."""
    assert redact("Send it to 12345678901 today").findings == ()


# --- #155: context rules before the local redaction model ----------------------


@pytest.mark.parametrize(
    ("text", "secret", "kind"),
    [
        ("PIN number 1234 for the card", "1234", "PASSWORD"),
        ("my password was changed to Sunset#2026", "Sunset#2026", "PASSWORD"),
        ("router login: admin / Tr0ub4dor&3", "Tr0ub4dor&3", "PASSWORD"),
        ("creds for staging: user deploy, pw K9!vx77qp", "K9!vx77qp", "PASSWORD"),
        ("the laptop unlocks with mia1987rocks", "mia1987rocks", "PASSWORD"),
        (
            "use 'correct horse battery' as the passphrase",
            "correct horse battery",
            "PASSWORD",
        ),
        ("Security answer for the bank is Rexie", "Rexie", "PASSWORD"),
        ("password to the wifi: hunter2", "hunter2", "PASSWORD"),  # #279
        ("the password to my router is Qx7-blue", "Qx7-blue", "PASSWORD"),  # #279
        # #348 review: the word after "to" can be the secret itself.
        ("password to hunter2 is wrong", "hunter2", "PASSWORD"),
        (
            "I reset the password to Summer2026: please note it",
            "Summer2026",
            "PASSWORD",
        ),
        ("wifi password to Hx9q2z = new", "Hx9q2z", "PASSWORD"),
        ("Your code: 552 913.", "552 913", "OTP"),
        ("Alarm disarm code: 4-4-1-9", "4-4-1-9", "OTP"),
        ("use 908172 to approve", "908172", "OTP"),
        ("Door code is 2580", "2580", "OTP"),
        ("Visa ending 1881, cvv 737", "737", "CVV"),
        ("checking 4400-1234-5678", "4400-1234-5678", "ACCOUNT"),
        ("Send the deposit to 3301 4422 9917 today", "3301 4422 9917", "ACCOUNT"),
        (
            "iban: fr14 2004 1010 0505 0001 3m02 606",
            "fr14 2004 1010 0505 0001 3m02 606",
            "IBAN",
        ),
        ("passport no. X12345678, expires 2031", "X12345678", "GOV_ID"),
        ("My SSN is 123 45 6789 for the form", "123 45 6789", "GOV_ID"),
        ("Driver's licence D1234-56789-01234", "D1234-56789-01234", "GOV_ID"),
        ("UK NI number QQ 12 34 56 C", "QQ 12 34 56 C", "GOV_ID"),
        ("PAN ABCDE1234F", "ABCDE1234F", "GOV_ID"),
        ("EIN 12-3456789", "12-3456789", "GOV_ID"),
        ("California DL Y1234567", "Y1234567", "GOV_ID"),
        ("type 7719 in the app", "7719", "OTP"),
        ("alarm: 4471", "4471", "OTP"),
        # A value that only starts with a marker is still a value (review).
        ("password: [REDACTED:X]hunter2!", "hunter2", "PASSWORD"),
        # Second review: birth-year PINs, gaps in the bank and id rules.
        ("alarm code 1984", "1984", "OTP"),
        ("door code: 1999", "1999", "OTP"),
        ("safe combination 2001", "2001", "OTP"),
        ("Use 1990 to unlock the door", "1990", "OTP"),
        ("Enter 2001 on the keypad", "2001", "OTP"),
        ("pw: 1.0-Tr0ub4dor-3", "1.0-Tr0ub4dor-3", "PASSWORD"),
        ("transfer to acct (12345678901)", "12345678901", "ACCOUNT"),
        ("Bank call: 12345678901", "12345678901", "ACCOUNT"),
        ("Wire ref: sort 12345678", "12345678", "ACCOUNT"),
        ("EIN 123456789", "123456789", "GOV_ID"),
        # Coordinator: a bare code after "enter" is still a code (main
        # redacted it), and so is a grouped one with nothing after it.
        ("Enter 552913", "552913", "OTP"),
        ("enter 381-204 on the page", "381-204", "OTP"),
        ("Please verify 77441093 now", "77441093", "OTP"),
        ("PAN abcde1234f", "abcde1234f", "GOV_ID"),
    ],
)
def test_context_rules_redact(text: str, secret: str, kind: str) -> None:
    result = redact(text)
    assert secret not in result.text, result.text
    assert kind in {f.kind for f in result.findings}


@pytest.mark.parametrize(
    "text",
    [
        # Positive controls for the rules above: the same words, no secret.
        "The password reset email never arrived.",
        "Ask the password manager later.",
        "PIN pad demo at the bank on Friday",
        "pin to the board is fine",  # #348 review: a drawing pin
        "I sent the password to the team yesterday",  # #279: no value
        "Postal code 10115 Berlin",
        "Error code 404 again",
        "I'll pass on the party.",
        "The answer is yes, see you Tuesday.",
        "Send it to 12345678901 today",
        "Route 66 trip in July",
        "Use the code review checklist.",
        "My SSN form is at home",
        "Passport photos at 3pm",
        # Found by the slice 3 review: years, dates, phones, ids, versions.
        "Enter 2026 in the year field",
        "Type 2026 or later",
        "Use 2025 to compare",
        "use 1000 to 2000 words",
        "Lock 2026 budget",
        "the alarm 0700",
        "safe 2025 harbour",
        "Bank holiday on 25 12 2026; transfer window 2026-12-24",
        "Call the bank on phone 020 7946 0958 today",
        "I spoke to the bank, call ref 98765432",
        "Order ID number AB1234CD",
        "ID number: EMP-2026-0042",
        "DL 1234567 departs at 9",
        "PAN 123456",
        "Ein 123456",
        "CID 2026 conference",
        "the app opens with v2.1",
        "user guide / v2.0-beta",
        "Login page / 2026-redesign",
        "The key is Q3-2026 roadmap",
        "Bank details, order: 87654321",
        # Coordinator review: numbers in outbound drafts near "verify",
        # "enter", "code" or a bank word that aren't codes or accounts.
        "Please verify the 15000 invoice before Friday",
        "enter 5000 steps in the tracker",
        "transfer 25000000 shares to the trust",
        "enter 1500000 steps for the year",
        "verify the 2500000 invoice total",
        "enter $2500000 for the budget",
        # Email addresses whose local part is a keyword are not values.
        "Write to key@team.example or john.pw@company.example today",
        "pass@shop.example handles returns",
        "The bank wired a deposit of $25000000 today",
        "Area code 555 123 4567 is the office line",
        "Enter 2026 in the year field and verify the date",
    ],
)
def test_context_rules_leave_ordinary_text(text: str) -> None:
    assert redact(text).findings == (), redact(text).text


def test_a_phone_number_after_code_is_not_split_into_a_code() -> None:
    out = redact("call me, my code 555 123 4567 works").text
    assert "555 123 4567" in out, out


def test_an_international_phone_number_in_a_bank_sentence_stays() -> None:
    out = redact("bank transfer query, call +44 20 7946 0958").text
    assert "20 7946 0958" in out, out


def test_redacting_again_keeps_the_first_kind() -> None:
    """A marker inside a loose value isn't swallowed into a PASSWORD one."""
    assert redact("I'll pass x[REDACTED:CARD] on").findings == ()


# #155: the filter sees every email. These took seconds (quadratic) before
# the overlap check and the code-on-its-line rule were bounded. #569: the
# guarantee is that the cost stays linear, so it is checked as a ratio, not
# in seconds: a fixed bound failed on a slow CI runner (3.1 s against 3.0)
# with nothing quadratic, after #522's stage doubled the constant.
_ADVERSARIAL: list[tuple[str, Callable[[int], str], int]] = [
    ("PIN", lambda n: "PIN " * n, 40000),  # thousands of findings on one line
    # The same with a digit: #522's password stage runs (#569 skips it
    # without one), so its cost is covered too.
    ("PIN digit", lambda n: "PIN " * n + "1", 40000),
    ("code", lambda n: "code " * n, 40000),  # a code word over and over
    ("password words", lambda n: "password" + " number is was to" * n + " x", 6000),
    ("bank dashes", lambda n: "bank " + "1-" * n, 40000),
    # Second review: a keyword then a long run of spaces and no value
    # (quadratic backtracking before the possessive quantifiers).
    ("door code", lambda n: "door code" + " " * n + "x", 120000),
    ("gate code", lambda n: "gate code" + " " * n, 120000),
    ("passport", lambda n: "passport" + " " * n, 120000),
    ("ssn", lambda n: "ssn" + " " * n, 120000),
    ("DL", lambda n: "DL" + " " * n, 120000),
    ("EIN", lambda n: "EIN" + " " * n, 120000),
    ("password", lambda n: "password" + " " * n, 120000),
    ("key", lambda n: "key" + " " * n, 120000),
    ("alarm", lambda n: "alarm" + "\u3000" * n, 80000),
]


def _seconds(text: str, tries: int) -> float:
    """The fastest of ``tries`` runs: noise only ever adds time."""
    best = float("inf")
    for _ in range(tries):
        start = time.perf_counter()
        redact(text)
        best = min(best, time.perf_counter() - start)
    return best


@pytest.mark.parametrize(
    ("make", "size"),
    [pytest.param(make, size, id=name) for name, make, size in _ADVERSARIAL],
)
def test_long_adversarial_text_stays_linear(
    make: Callable[[int], str], size: int
) -> None:
    """Four times the text costs about four times as much (linear), never
    about sixteen (quadratic): the ratio is measured in the same run, so a
    slow machine slows both sides. A ratio over 8 is measured once more
    before it fails. The ceiling, about 6x the slowest case here (PIN
    digit, 1.6 s locally), catches a large slowdown that stays linear."""
    small, full = make(size // 4), make(size)
    quarter = _seconds(small, 3)
    whole = _seconds(full, 1)
    if whole >= 10.0 or whole >= 8 * quarter:  # one stalled run fails neither
        quarter = min(quarter, _seconds(small, 3))
        whole = min(whole, _seconds(full, 2))
    assert whole < 10.0, f"{whole:.3f}s"
    assert whole < 8 * quarter, f"{whole:.3f}s for 4x the text of {quarter:.3f}s"


# --- ported from Presidio (#451) and URL tokens (#178) ------------------------------


def _with_check_digits(country: str, bban: str) -> str:
    """An IBAN with correct mod-97 check digits (for shapes that are wrong)."""
    numeric = "".join(str(int(c, 36)) for c in bban + country + "00")
    return f"{country}{98 - int(numeric) % 97:02d}{bban}"


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        # Belgium and Austria end on a group of four, so the next group was
        # read as part of the IBAN and the mod-97 check failed.
        ("Pay to BE68 5390 0754 7034 1500 EUR today", "BE68 5390 0754 7034"),
        ("Pay to BE68 5390 0754 7034 SENT", "BE68 5390 0754 7034"),
        ("IBAN AT61 1904 3002 3457 3201 2026", "AT61 1904 3002 3457 3201"),
        ("iban at61 1904 3002 3457 3201 2026", "at61 1904 3002 3457 3201"),
    ],
)
def test_an_iban_followed_by_a_group_is_still_found(text: str, secret: str) -> None:
    result = redact(text)
    assert secret not in result.text
    assert [f.kind for f in result.findings] == ["IBAN"]
    assert result.text.endswith(text[text.index(secret) + len(secret) :])  # rest kept


# The IBAN registry's example per country (public documentation numbers).
REGISTRY_EXAMPLES = [
    "AD1200012030200359100100",
    "AE070331234567890123456",
    "AL47212110090000000235698741",
    "AT611904300234573201",
    "AZ21NABZ00000000137010001944",
    "BA391290079401028494",
    "BE68539007547034",
    "BG80BNBG96611020345678",
    "BH67BMAG00001299123456",
    "BR1800360305000010009795493C1",
    "BY13NBRB3600900000002Z00AB00",
    "CH9300762011623852957",
    "CR05015202001026284066",
    "CY17002001280000001200527600",
    "CZ6508000000192000145399",
    "DE89370400440532013000",
    "DK5000400440116243",
    "DO28BAGR00000001212453611324",
    "EE382200221020145685",
    "EG380019000500000000263180002",
    "ES9121000418450200051332",
    "FI2112345600000785",
    "FO6264600001631634",
    "FR1420041010050500013M02606",
    "GB29NWBK60161331926819",
    "GE29NB0000000101904917",
    "GI75NWBK000000007099453",
    "GL8964710001000206",
    "GR1601101250000000012300695",
    "GT82TRAJ01020000001210029690",
    "HR1210010051863000160",
    "HU42117730161111101800000000",
    "IE29AIBK93115212345678",
    "IL620108000000099999999",
    "IQ98NBIQ850123456789012",
    "IS140159260076545510730339",
    "IT60X0542811101000000123456",
    "JO94CBJO0010000000000131000302",
    "KW81CBKU0000000000001234560101",
    "KZ86125KZT5004100100",
    "LB62099900000001001901229114",
    "LC55HEMM000100010012001200023015",
    "LI21088100002324013AA",
    "LT121000011101001000",
    "LU280019400644750000",
    "LV80BANK0000435195001",
    "LY83002048000020100120361",
    "MC5811222000010123456789030",
    "MD24AG000225100013104168",
    "ME25505000012345678951",
    "MK07250120000058984",
    "MR1300020001010000123456753",
    "MT84MALT011000012345MTLCAST001S",
    "MU17BOMM0101101030300200000MUR",
    "NL91ABNA0417164300",
    "NO9386011117947",
    "PK36SCBL0000001123456702",
    "PL61109010140000071219812874",
    "PS92PALS000000000400123456702",
    "PT50000201231234567890154",
    "QA58DOHB00001234567890ABCDEFG",
    "RO49AAAA1B31007593840000",
    "RS35260005601001611379",
    "SA0380000000608010167519",
    "SC18SSCB11010000000000001497USD",
    "SE4550000000058398257466",
    "SI56263300012039086",
    "SK3112000000198742637541",
    "SM86U0322509800000000270100",
    "TL380080012345678910157",
    "TN5910006035183598478831",
    "TR330006100519786457841326",
    "UA213223130000026007233566001",
    "VA59001123000012345678",
    "VG96VPVG0000012345678901",
    "XK051212012345678906",
]


def _grouped(iban: str) -> str:
    return " ".join(iban[i : i + 4] for i in range(0, len(iban), 4))


@pytest.mark.parametrize("iban", REGISTRY_EXAMPLES, ids=lambda e: e[:2])
def test_every_registry_example_is_redacted_in_every_form(iban: str) -> None:
    """One example per country in the table (and XK, BR, ... outside it):
    plain, grouped, lower case. Four of Presidio's entries were short of the
    registry (MU, PS, PT, QA); this would have caught them."""
    length = iban_length(iban[:2])
    assert length is None or length == len(iban)
    for form in (iban, _grouped(iban), iban.lower(), _grouped(iban).lower()):
        result = redact(f"Pay {form} now")
        assert [f.kind for f in result.findings] == ["IBAN"], form
        assert result.text == f"Pay {marker('IBAN')} now"


def test_iban_length_and_shape_per_country() -> None:
    assert iban_length("DE") == 22
    assert iban_length("gb") == 22
    assert iban_length("XX") is None
    # Control: a well-formed GB IBAN made by the helper is valid.
    assert iban_valid(_with_check_digits("GB", "WEST12345698765432"))
    # mod-97 right, shape wrong: digits where GB has its bank letters, or
    # one character too many.
    assert not iban_valid(_with_check_digits("GB", "1234" + "12345698765432"))
    assert not iban_valid(_with_check_digits("GB", "WEST123456987654321"))


def test_a_number_longer_than_its_iban_is_not_cut_into_one() -> None:
    """The cut must fall between groups: a 26-character run that starts like
    a German IBAN is something else (and fails mod-97 whole, as before)."""
    assert "IBAN" not in {
        f.kind for f in redact("ref DE893704004405320130001234").findings
    }


@pytest.mark.parametrize(
    "text",
    [
        "the ABA for Chase is 021000021",
        "Chase routing number for wires: use 021000021 please",
        "routing no. 0210-0002-1 ok",
    ],
)
def test_a_routing_number_in_a_routing_sentence_is_redacted(text: str) -> None:
    result = redact(text)
    assert "021000021" not in result.text and "0210-0002-1" not in result.text
    assert marker("ACCOUNT") in result.text
    assert aba_valid("021000021")


@pytest.mark.parametrize(
    "text",
    [
        "routing number for the order is 123456789",  # fails the checksum
        "Version 021000021 of the routing table",  # keyword after the number
        "routing changed. Order 021000021 shipped",  # another sentence
        "The routing number is in the footer; invoice 021000021 is paid",
    ],
)
def test_a_routing_sentence_without_a_routing_number_stays(text: str) -> None:
    assert redact(text).text == text


def test_debit_is_a_banking_word() -> None:
    assert "3301 4422 9917" not in redact_text("The debit went to 3301 4422 9917")
    text = "a debit of $25000000 was refused"  # control: an amount
    assert redact_text(text) == text


@pytest.mark.parametrize(
    ("text", "secret", "kept"),
    [
        (
            "Your link: https://app.example.com/magic-a8Fk29dLq0ZpX7vB3nM2",
            "a8Fk29dLq0ZpX7vB3nM2",
            "/magic",
        ),
        (
            "https://example.com/reset_password_9f8e7d6c5b4a3f2e1d0c",
            "9f8e7d6c5b4a3f2e1d0c",
            "/reset_password",
        ),
        (
            "https://example.com/reset-password-9f8e7d6c5b4a3f2e1d0c",
            "9f8e7d6c5b4a3f2e1d0c",
            "/reset-password",
        ),
    ],
)
def test_url_tokens_glued_to_their_keyword(text: str, secret: str, kept: str) -> None:
    """#178: a token in the keyword's own segment. Only the token goes (an
    encoded link inside a parameter goes whole: see the tests below)."""
    result = redact(text)
    assert secret not in result.text
    assert kept in result.text
    assert [f.kind for f in result.findings] == ["URL_TOKEN"]
    assert text[result.findings[0].start : result.findings[0].end].endswith(secret)
    assert redact_text(result.text) == result.text  # stable on a second pass


@pytest.mark.parametrize(
    "text",
    [
        "https://example.com/login-page",
        "https://example.com/auth-callback-v2",
        "https://example.com/reset-password",
        # Slugs, not tokens: no 12+ run between the dashes.
        "https://blog.example.com/auth-best-practices-for-2026",
        "https://example.com/login-with-google-2fa",
        "https://example.com/token-economics-explained-2025",
        "https://example.com/r?u=https%3A%2F%2Fnews.example.com%2Farticle%3Fid%3D42",
    ],
)
def test_ordinary_glued_or_encoded_urls_are_left_alone(text: str) -> None:
    assert "URL_TOKEN" not in {f.kind for f in redact(text).findings}


# --- #178 review: deeper nesting, more glue, fewer false positives -------------------

_TOK = "".join(("Zq81", "mXr2", "Pt5v", "Lw0c", "9kQe"))  # a fake token
_RESET = "https://id.example.org/reset?token=" + _TOK


def _enc(value: str) -> str:
    return quote(value, safe="")


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/go?u=" + _enc(_enc(_RESET)),  # double-encoded
        # A tracker, then a redirect, then the reset link.
        "https://t.example/c?next="
        + _enc("https://mid.example/r?next=" + _enc(_RESET)),
        "https://example.com/go?continue="
        + _enc("//id.example.org/reset?token=" + _TOK),
        "https://example.com/go?continue=" + _enc("/reset?token=" + _TOK),
        "https://t.example/ls/click/" + _enc(_RESET) + "/x",  # in a path segment
        "https://example.com/app-v2-login-" + _TOK,
        "https://example.com/magic~" + _TOK,
        "https://example.com/magic" + _TOK,
        "https://example.com/reset-1:" + _TOK,
    ],
)
def test_more_url_token_shapes_are_redacted(url: str) -> None:
    result = redact(f"Open {url} now")
    assert _TOK not in result.text
    assert marker("URL_TOKEN") in result.text
    assert redact(result.text).text == result.text  # a second pass finds nothing


def test_a_glued_token_loses_its_random_prefix_parts_too() -> None:
    text = redact("https://example.com/magic-link-AbCdEfGhIjK-" + _TOK).text
    assert _TOK not in text and "AbCdEfGhIjK" not in text
    assert "/magic-link[REDACTED:" in text  # the readable words stay


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/blog/login-tips-2024-edition-for-beginners",
        "https://example.com/docs/verification-process-step2-overview",
        "https://example.com/how-to-reset-your-router-in-3-easy-steps",
        "https://example.com/help/magic-mouse-2-setup",
        "https://example.com/news/reset-guide-v2-2024-08-15",
        "https://example.com/docs/auth-v2-migration-guide-2024",
        "https://example.com/go?continue=" + _enc("https://example.org/docs?page=2"),
    ],
)
def test_ordinary_links_with_keywords_stay_whole(url: str) -> None:
    assert redact(url).text == url


_B64 = "".join(("Xk9mLq2Zt7Vb", "-Rn4Wc8Ys1Hd", "_Jf"))  # ends in a short part
_B64B = "".join(("q8Zt-3vLx", "_Wm9kP2r-Ab"))


@pytest.mark.parametrize(
    ("url", "secret"),
    [
        ("https://app.example.com/login-" + _B64, _B64),
        ("https://app.example.com/magic_link_" + _B64B, "Wm9kP2r"),
    ],
)
def test_a_glued_token_ending_in_a_short_part_is_redacted(
    url: str, secret: str
) -> None:
    text = redact(url).text
    assert secret not in text and "Rn4Wc8Ys1Hd" not in text


def test_a_tracker_link_redacts_the_same_on_a_second_pass() -> None:
    inner = _enc("https://app.example.com/verify/" + "".join(("abc123", "def4567")))
    url = (
        "https://abcd.r.us-east-1.awstrack.me/L0/https:"
        + inner[len("https%3A") :]
        + "/1/0100018c2b3a4d5e-7f8a9b0c-1d2e-3f4a-5b6c-7d8e9f0a1b2c-000000/"
        + "".join(("Xy9ZabCDe1", "fGhIjk=345"))
    )
    once = redact(url).text
    assert "abc123def4567" not in once
    assert redact(once).text == once


# --- #458: links next to password and sign-in words --------------------------------

_LINK_TOKEN = "a8Fk" + "29dLq0ZpX7vB3nM2"
_LONG = "abcDEF123456" + "ghiJKL789xyz"


@pytest.mark.parametrize(
    "text",
    [
        f"Sign in: https://app.example.com/magic/{_LINK_TOKEN}",
        f"sign-in link https://x.example/magic/{_LINK_TOKEN}",
        f"login at https://x.example/magic/{_LINK_TOKEN}",
        f"password: https://x.example/reset?token={_LINK_TOKEN}",
        f"key: https://x.example/k?code={_LINK_TOKEN}",
        f"Your password https://x.example/reset-password/{_LINK_TOKEN} expires",
        f"https://example.com/reset-password/{_LINK_TOKEN}?x=1.",
        f"login: admin / https://b.example/magic/{_LONG}",
        f"https://x.example/x?password={_LONG}&pw=Hunter22!",
        f"[Sign in](https://app.example.com/magic/{_LINK_TOKEN})",
        f"Sign in: <https://app.example.com/magic/{_LINK_TOKEN}>.",
        f"Reset your password [here](https://x.example/reset/{_LINK_TOKEN})",
        f"[Reset password](https://x.example/reset-password/{_LINK_TOKEN}).",
        "Sign in: https://x.example/?card=4111111111111111",
        "pw: <https://x.example/?pin=1234>",
        "https://x.example/?pw=Hunter22!",
    ],
)
def test_a_redacted_link_is_stable_on_a_second_pass(text: str) -> None:
    """The executor reruns the filter on approved text and refuses on any
    finding (ADR 0022 D5). The second pass used to read the rest of the
    link as a PASSWORD ("Sign in: https:/[REDACTED:PASSWORD]")."""
    once = redact_text(text)
    assert _LINK_TOKEN not in once and _LONG not in once
    assert "4111111111111111" not in once and "Hunter22!" not in once
    assert redact(once, recheck=True).findings == ()


def test_a_word_after_a_password_url_is_not_a_password() -> None:
    text = "https://example.com/reset-password then /help"
    assert redact_text(text) == text


def test_a_url_tail_after_a_password_word_is_redacted_stably() -> None:
    """Over-redaction is the safe side: "?x=1." may be a secret."""
    once = redact_text("https://example.com/reset-password?x=1.")
    assert "x=1" not in once
    assert redact_text(once) == once


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("Go to https://app.example.com/reset-password Hunter22!", "Hunter22!"),
        ("https://x.example/password is Hunter22!", "Hunter22!"),
        ("see /settings/password Tr0ub4dor&3", "Tr0ub4dor&3"),
        ("www.x.example/password Hunter22!", "Hunter22!"),
        ("https://x.example/pw/Hunter22!", "Hunter22!"),
        (f"https://x.example/reset-password#{_LONG} now", _LONG),
        ("password: https://user:Hunter22!@x.example", "Hunter22!"),
        ("password: www.Hunter22!", "Hunter22!"),
        ("login: admin //Hunter22!", "Hunter22!"),
        ("https://x.example/login?user=a&pw=Hunter22", "Hunter22"),
        ("user/password: hunter2", "hunter2"),
        ("https://x.example/reset-password: Hunter22x", "Hunter22x"),
        ("Sign in: admin / Tr0ub4dor&3", "Tr0ub4dor&3"),
        ("https://x.example/password fluffybunny", "fluffybunny"),
        ("https://x.example/reset-password correcthorsebattery", "correcthorsebattery"),
        ("https://x.example/password\nsecretword", "secretword"),
        # Literal markers next to real values (second #458 review).
        (
            "https://x.example/?c=4111111111111111" + marker("URL_TOKEN"),
            "4111111111111111",
        ),
        ("https://x.example/?ssn=123-45-6789" + marker("URL_TOKEN"), "123-45-6789"),
        ("https://x.example/?pw=Hunter22!" + marker("URL_TOKEN"), "Hunter22!"),
        ("https://x.example/password:Hunter22!" + marker("URL_TOKEN"), "Hunter22!"),
        (
            "password [Hunter22!](https://x.example/a/" + marker("URL_TOKEN") + ")",
            "Hunter22!",
        ),
        ("x " + marker("PASSWORD") + "abc1", "abc1"),
        # A marker glued to a secret outside a link doesn't hide it.
        ("password: Hunter22" + marker("URL_TOKEN"), "Hunter22"),
    ],
)
def test_passwords_near_urls_are_still_redacted(text: str, secret: str) -> None:
    """Controls for #458 (several from its review): only a link's own
    redacted token, and a plain word after a password URL, are let through."""
    once = redact_text(text)
    assert secret not in once
    assert redact(once, recheck=True).findings == ()


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("password: https://user:Hunter22!@host.com/x/[REDACTED]", "Hunter22!"),
        ("password: https://x.com/Hunter22!/[REDACTED]", "Hunter22!"),
        ("PASSWORD: https://x.com/#Hunter22![REDACTED]", "Hunter22!"),
        ("password: https://x.com/=Hunter22![REDACTED]", "Hunter22!"),
        ("pw: (https://user:Hunter22!@host.com/x/[REDACTED])", "Hunter22!"),
        ('password: "https://x.com/Hunter22!/[REDACTED]"', "Hunter22!"),
        ("password: https://x.com/sunshine/[REDACTED]", "sunshine"),
        ("password: https://x.com/sunshine/" + marker("URL_TOKEN"), "sunshine"),
    ],
)
def test_a_typed_marker_never_hides_a_password_on_a_first_pass(
    text: str, secret: str
) -> None:
    """#468 review: the link-around-a-marker skip runs only on a recheck of
    the filter's own output (``recheck=True``), never on raw text."""
    assert secret not in redact_text(text)


# --- #464: leaks found in the #451 review ------------------------------------------


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("card 4111 1111 1111 1112", "4111 1111 1111 1112"),  # one digit off
        ("my card is 4111111111111112", "4111111111111112"),
        ("debit 5500-0000-0000-0005", "5500-0000-0000-0005"),
        ("ref 1234 5678 9012 3456 ok", "1234 5678 9012 3456"),  # grouped like one
        ("amex 3714 496353 98432", "3714 496353 98432"),
    ],
)
def test_a_card_number_with_a_bad_check_digit_is_redacted(
    text: str, secret: str
) -> None:
    once = redact(text)
    assert secret not in once.text
    assert [f.kind for f in once.findings] == ["CARD"]
    assert redact(once.text).findings == ()


@pytest.mark.parametrize(
    "text",
    [
        "order 1234567890123",
        "tracking 9400111899223100123456",
        "call +44 20 7946 0958",
        "invoice 2026-0001-2345-678",
    ],
)
def test_long_numbers_without_card_context_are_left_alone(text: str) -> None:
    """Controls: no card word before them and not grouped like a card."""
    assert redact_text(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "DE89-3704-0044-0532-0130-00",
        "De89 3704 0044 0532 0130 00",
        "de89 3704 0044 0532 0130 00",
        "Gb82WeSt12345698765432",
        "XX12 DE89 3704 0044 0532 0130 00",
        "IBAN: XX12-DE89-3704-0044-0532-0130-00",
        "AB12 CD34 GB82 WEST 1234 5698 7654 32",
    ],
)
def test_ibans_dashed_mixed_case_or_behind_a_decoy_are_redacted(text: str) -> None:
    once = redact(text)
    digits = "".join(ch for ch in text if ch.isdigit())
    assert digits[-10:] not in "".join(ch for ch in once.text if ch.isdigit())
    assert "IBAN" in {f.kind for f in once.findings}
    assert redact(once.text).findings == ()


@pytest.mark.parametrize(
    "text",
    [
        "Dear Mr Smith, see Ab12 Cdef Ghij",
        "part no. XY12-ABCD-EFGH-IJKL",
        "De89 3704 0044 0532 0130 01",  # bad check digits
    ],
)
def test_iban_shaped_text_that_fails_the_check_is_left_alone(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "Tracking 9400 1000 0000 0000 0000 00",
        "Tracking 9400 1111 2222 3335 4444",
        "cc: bob, order 12345678901234",
        "Pan-fried, order no 1234567890123",
        "Discover our deals: invoice 2026120712304",
        "Visa appointment ref 2026120700001234",
        "my credit score; phone 0049 1512 3456 789",
        "Card table delivery, tracking 1Z9999999999999999",
    ],
)
def test_everyday_words_and_long_grouped_numbers_are_not_cards(text: str) -> None:
    """#464 review: false positives of the first version."""
    assert redact_text(text) == text


def test_a_redacted_card_is_not_card_context_on_the_second_pass() -> None:
    """#464 review: "[REDACTED:CARD]" contains the word CARD; the number after
    it must not become a card on the executor's recheck."""
    once = redact_text("Paid with 4111111111111111, order 1234567890123 shipped")
    assert once == "Paid with [REDACTED:CARD], order 1234567890123 shipped"
    assert redact(once, recheck=True).findings == ()
    assert redact(once).findings == ()


@pytest.mark.parametrize(
    "text",
    [
        "ssn 123-45-6789 1234 5678 9012 3456",
        "DE89 3704 0044 0532 0130 00 1234 5678 9012 3456",
        "amex GB82 WEST 1234 5698 7654 32 - 1234567890123",
        "Your card [REDACTED:CARD]s 1234567890123",
    ],
)
def test_card_checks_agree_on_both_passes(text: str) -> None:
    """#464 re-review: a marker where the first pass saw digits (next to a
    grouped number, or between a card word and a number) gives the same
    answer on the recheck."""
    once = redact_text(text)
    assert redact(once, recheck=True).findings == ()


# --- #473: a card next to a short number; OTP stable on the second pass ------

_CARD = "4111" + "1111" * 3


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("qty 2 4111 1111 1111 1111", "qty [REDACTED:CARD]"),
        (f"Visa {_CARD} 05 2027", "Visa [REDACTED:CARD]"),
        (f"Visa {_CARD} 05/27", "Visa [REDACTED:CARD]/27"),
        ("DE89 4111 1111 1111 1111", "DE[REDACTED:CARD]"),
        (f"ref-{_CARD}", "ref-[REDACTED:CARD]"),
        ("12 4111 1111 1111 1111 05 2027", "[REDACTED:CARD]"),
        ("Card 4111 1111 1111 1111 12 27", "Card [REDACTED:CARD] 27"),  # #464
        # #473 review: more neighbours, line breaks, two cards in one run.
        ("qty 123 4111 1111 1111 1111", "qty [REDACTED:CARD]"),
        ("qty 2\n4111\n1111\n1111\n1111", "qty 2\n[REDACTED:CARD]"),
        ("1 2 4111 1111 1111 1111", "[REDACTED:CARD]"),
        ("4111 1111 1111 1111 1 05 2027", "[REDACTED:CARD]"),
        ("4111 1111 1111 1111 2027", "[REDACTED:CARD] 2027"),
        (f"1 {_CARD} {_CARD}", "[REDACTED:CARD] [REDACTED:CARD]"),
        ("4111 1111 1111 1111 123", "[REDACTED:CARD]"),  # 4-4-4-4 after 4-4-4-4-3
        ("3782 822463 10005 1234", "[REDACTED:CARD]"),  # Amex and its CID
        ("exp 2027 4111 1111 1111 1111", "exp [REDACTED:CARD]"),
        ("Invoice 10042\n4111 1111 1111 1111", "Invoice 10042\n[REDACTED:CARD]"),
        # #473 re-review: a zero-padded card is still a card.
        (f"0{_CARD}-12", "[REDACTED:CARD]"),
        (f"20 0{_CARD}", "[REDACTED:CARD]"),
        (f"000{_CARD}-01", "[REDACTED:CARD]"),
        # #473 third review: a column of numbers keeps its other rows; glued
        # Luhn-valid digits count, as in the CARD rule.
        (
            "Amounts\n12\n40\n4012888888881881\n55",
            "Amounts\n12\n40\n[REDACTED:CARD]\n55",
        ),
        ("2 4111 1111 1111 1111a", "[REDACTED:CARD]a"),
        (f"Visa: 2 {_CARD}x", "Visa: [REDACTED:CARD]x"),
        ("2 4111  1111 1111 1111", "[REDACTED:CARD]"),
        # A rule's span breaks the chain, as its marker does on the recheck.
        (f"{_CARD} 12 123-45-6789", "[REDACTED:CARD] [REDACTED:SSN]"),
        (
            "verification code 482913 1 4111 1111 1111 1111",
            "verification code [REDACTED:OTP] [REDACTED:CARD]",
        ),
        # Leftover digits around a card are taken too: no new number later.
        (f"822463 0527 {_CARD} 05 1111 05 482913", "[REDACTED:CARD]"),
        (f"code 822463 {_CARD} 123", "code [REDACTED:CARD]"),
    ],
)
def test_a_card_next_to_a_short_number_is_redacted(text: str, expected: str) -> None:
    """#473: the CARD rule's run takes in the neighbours and fails Luhn; the
    retry redacts the whole chain holding a card. Stable on the recheck."""
    once = redact_text(text)
    assert once == expected
    assert redact(once, recheck=True).findings == ()


@pytest.mark.parametrize(
    "text",
    [
        "tracking 1234 5678 9012 3456 7890 12",
        "4111 1111 1111 1112 05",  # bad check digit, no card word
        "order 2 of 3, total 1234",
        "call 555-123-4567 ext 12",
        "2026-12-08 10:30",
        "qty 2 1234 5678",
        "x1234567890123456y",  # glued to letters: an id
    ],
)
def test_short_numbers_and_long_runs_stay(text: str) -> None:
    """Controls for the retry: only a Luhn-valid, card-shaped remainder
    counts."""
    assert redact_text(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "otp 123456 1234",
        "code is 354760 then 8237",
        "Your OTP: 482913, order 5521",
        "verification code 123456 or 7890",
    ],
)
def test_otp_is_stable_on_the_second_pass(text: str) -> None:
    """#473: a value after a marker (or after the code word inside a marker,
    "[REDACTED:OTP] 1234") is taken by the first pass's next round, so the
    recheck finds nothing new."""
    once = redact_text(text)
    assert "[REDACTED:OTP]" in once
    assert redact(once, recheck=True).findings == ()


def _codes(n: int) -> list[str]:
    return [str(482913 + 68294 * i) for i in range(n)]


@pytest.mark.parametrize(
    "template",
    [
        "OTP {0} or {1}",
        "verification code {0}, backup {1}",
        "Codes: otp {0} {1} {2}",
        "Your code is {0}; if it fails use {1} or {2}",
        "otp {0}\n{1}",
    ],
)
def test_every_code_after_one_code_word_is_redacted(template: str) -> None:
    """#473 re-review: the first pass took only the first code after a code
    word, and the recheck (which #473 had made skip a code after an OTP
    marker) let the rest out. Now the first pass reruns on its own output
    until nothing more is found: every code goes, and the recheck agrees."""
    codes = _codes(3)
    text = template.format(*codes)
    once = redact_text(text)
    for code in codes[: template.count("{")]:
        assert code not in once, (text, once)
    assert redact(once, recheck=True).findings == ()


def test_a_code_left_by_the_first_pass_fails_closed_on_the_recheck() -> None:
    """The recheck has no OTP skip: a code after an OTP marker that reaches
    the executor unredacted (text this filter didn't produce) is found."""
    code = _codes(1)[0]
    found = redact(f"[REDACTED:OTP] or {code}", recheck=True).findings
    assert [f.kind for f in found] == ["OTP"]


@pytest.mark.parametrize("sep", [", ", "\n", " or "])
@pytest.mark.parametrize("count", [9, 12, 40])
def test_a_long_chain_of_codes_is_redacted_whole(sep: str, count: int) -> None:
    """#473 re-review: model input and logs get only the first pass, so it
    runs until a round finds nothing. Past eight rounds the digits left are
    swept up, so a crafted chain ends in a round or two."""
    codes = _codes(count)
    # The last code ends its line: one followed by text on a line of its own
    # ("...\n1029265 (ref 12)") is a gap of the line rule (#504).
    text = "Your otp " + sep.join(codes) + "\nref 12"
    once = redact_text(text)
    assert not any(code in once for code in codes), once
    assert redact(once, recheck=True).findings == ()
    found = redact(text).findings
    # Findings point into the input: digits, or two codes on adjacent lines
    # that the CARD rule took together (#504).
    assert all(text[f.start : f.end].replace("\n", "").isdigit() for f in found)


def test_a_long_chain_stays_linear() -> None:
    """A crafted chain of grouped codes, one per line, costs a few rounds,
    not one round per code."""
    import time

    lines = [f"{100 + i % 900} {200 + i % 700}" for i in range(4000)]
    text = "otp\n" + "\n".join(lines)
    started = time.perf_counter()
    once = redact_text(text)
    assert time.perf_counter() - started < 20
    assert redact(once, recheck=True).findings == ()


def test_a_typed_marker_never_hides_a_code_on_a_first_pass() -> None:
    """On a first pass a typed marker hides nothing (as #468)."""
    assert "123456" not in redact_text("otp [REDACTED] 123456")
    assert "123456" not in redact_text("otp [REDACTED:OTP] 123456")


def test_a_code_after_another_finding_is_redacted() -> None:
    """#473 review: an SSN between the code word and a code hid the code
    from the first round. Its marker no longer does: the next round takes
    the code, and the recheck agrees."""
    once = redact_text("verification code 123-45-6789 482913")
    assert once == "verification code [REDACTED:SSN] [REDACTED:OTP]"
    assert redact(once, recheck=True).findings == ()


def test_findings_point_into_the_original_text() -> None:
    """Spans from later rounds map back to the input, not to the marked-up
    output."""
    text = "OTP 482913 or 551207"
    found = redact(text).findings
    assert [text[f.start : f.end] for f in found] == ["482913", "551207"]


# #473 re-review: card groupings beyond 4-4-4-4 and 4-6-5, built at runtime.
_DINERS = "3056" + "930902" + "5904"


def _card_grouped(number: str, sizes: tuple[int, ...], sep: str = " ") -> str:
    parts, pos = [], 0
    for size in sizes:
        parts.append(number[pos : pos + size])
        pos += size
    return sep.join(parts)


@pytest.mark.parametrize(
    ("number", "sizes", "sep"),
    [
        (_CARD, (4, 8, 4), " "),
        (_CARD, (8, 8), " "),
        (_CARD, (8, 8), "\n"),
        (_CARD, (4, 8, 4), "-"),
        (_DINERS, (4, 6, 4), " "),
        (_CARD, (4, 4, 4, 4), "  "),
    ],
)
@pytest.mark.parametrize("around", ["qty 2 {} ship it", "Card {} 05 27", "{}"])
def test_any_card_grouping_next_to_a_short_number(
    number: str, sizes: tuple[int, ...], sep: str, around: str
) -> None:
    card = _card_grouped(number, sizes, sep)
    once = redact_text(around.format(card))
    assert "[REDACTED:CARD]" in once, once
    assert not any(part in once for part in card.split(sep) if len(part) >= 6)
    assert redact(once, recheck=True).findings == ()


@pytest.mark.parametrize("sep", [" - ", "\u00a0", " -", "- "])
def test_an_iban_with_spaced_dashes_or_no_break_spaces(sep: str) -> None:
    """#473 re-review: the IBAN candidate missed " - " and U+00A0."""
    iban = sep.join(["DE89", "3704", "0044", "0532", "0130", "00"])
    once = redact_text(f"Pay to {iban} by Friday")
    assert once == "Pay to [REDACTED:IBAN] by Friday"
    assert redact(once, recheck=True).findings == ()


# --- #504: a normalised view (Unicode separators, invisible characters) --------------
# Odd characters are built with chr() so the source stays ASCII.

_NBSP, _ZWSP, _SHY, _EN, _EM = (
    chr(0xA0),
    chr(0x200B),
    chr(0xAD),
    chr(0x2013),
    chr(0x2014),
)
_THIN, _NNBSP, _IDEO, _MINUS_SIGN = chr(0x2009), chr(0x202F), chr(0x3000), chr(0x2212)
_BULLET = chr(0x2022)
_CARD_GROUPS_4 = ["4111", "1111", "1111", "1111"]


def _stable(text: str) -> str:
    """Redact ``text``; the executor's recheck of the output finds nothing."""
    out = redact_text(text)
    assert redact(out, recheck=True).findings == (), out
    return out


@pytest.mark.parametrize(
    "sep",
    [
        "_",
        _NBSP,
        _ZWSP,
        " " + _ZWSP,
        _SHY,
        _EN,
        _EM,
        _MINUS_SIGN,
        _THIN,
        _NNBSP,
        _IDEO,
        "    ",
        " " * 12,
        "\t  ",
        "\n- ",
        "\n" + _BULLET + " ",
        "\n  * ",
    ],
    ids=lambda s: "+".join(f"U{ord(c):04X}" for c in s),
)
def test_a_card_with_any_separator_is_redacted(sep: str) -> None:
    card = sep.join(_CARD_GROUPS_4)
    text = f"Pay with {card} by Friday"
    result = redact(text)
    assert result.text.count(marker("CARD")) == 1, result.text
    assert "1111" not in result.text
    # The finding covers the original characters, separators included.
    [found] = result.findings
    assert text[found.start : found.end] == card
    assert redact(result.text, recheck=True).findings == ()


def test_a_card_in_full_width_digits_is_redacted() -> None:
    card = "".join(chr(0xFF10 + int(d)) for d in "".join(_CARD_GROUPS_4))
    assert _stable(f"card {card} ok") == f"card {marker('CARD')} ok"


def test_a_card_one_group_per_list_item_is_redacted() -> None:
    items = "\n".join(f"- {g}" for g in _CARD_GROUPS_4)
    out = _stable(f"My card:\n{items}\nthanks")
    assert "1111" not in out


@pytest.mark.parametrize(
    "text",
    [
        "ssn: 123.45.6789 thanks",
        "SSN 123 45 6789 thanks",
        "SSN: 123" + _NBSP + "45" + _NBSP + "6789",
        "Applicant 123" + _EN + "45" + _EN + "6789 ok",
        "id 123-" + _ZWSP + "45-6789 ok",
        "social security number 123.45.6789",
    ],
)
def test_an_ssn_with_odd_separators_is_redacted(text: str) -> None:
    out = _stable(text)
    assert marker("SSN") in out and "6789" not in out


@pytest.mark.parametrize(
    "text",
    [
        "Your verification code is 4 8 2 9 1 3.",
        "Your OTP: 48" + _ZWSP + "29" + _ZWSP + "13",
        "Your code: 482" + _NBSP + "913",
        "Your code: 482" + _THIN + "913",
        "code 4\t8\t2\t9\t1\t3",
        "Your code is 4  8  2  9  1  3",
    ],
)
def test_a_code_with_odd_spacing_is_redacted(text: str) -> None:
    out = _stable(text)
    assert marker("OTP") in out and "913" not in out and "1 3" not in out


@pytest.mark.parametrize(
    "sep",
    ["  -  ", _THIN, _NNBSP + "-" + _NNBSP, _EN],
    ids=["spaced", "thin", "nnbsp", "en"],
)
def test_an_iban_with_odd_separators_is_redacted(sep: str) -> None:
    iban = sep.join(["DE89", "3704", "0044", "0532", "0130", "00"])
    assert _stable(f"Pay to {iban} by Friday") == f"Pay to {marker('IBAN')} by Friday"


# Characters whose NFKC form is several characters or a digit: 1/4, 1/5, a
# superscript 2, circled 1, "1." and "(1)" in one character, ffi, m-squared.
_EXPANDING = [
    chr(c) for c in (0xBC, 0x2155, 0xB2, 0x2460, 0x2488, 0x2474, 0xFB03, 0x33A1)
]


@pytest.mark.parametrize("ch", _EXPANDING, ids=lambda c: f"U{ord(c):04X}")
def test_a_character_that_expands_to_digits_never_glues_onto_a_value(ch: str) -> None:
    """#504 review: "4111111111111111" + "1/4" read as 17+ digits and leaked;
    "1/5" between an account and an SSN broke the recheck."""
    card, ssn = "4111" + "1111" * 3, "123-45-6789"
    for text in (
        card + ch,
        f"{ssn}{ch}{ssn}",
        f"{ch}{ssn}",
        f"card 4111 1111 1111 1111{ch}4111 1111 1111 1111",
        f"otp 4111{ch}{ssn}",
    ):
        out = _stable(text)
        assert card not in out and "6789" not in out and "1111 1111" not in out, out


@pytest.mark.parametrize(
    "text",
    [
        "1" + _ZWSP + "4111" + "1111" * 3,  # an invisible character as the only gap
        "ref 9_123-45-6789",
        "IBAN GB82 WEST 1234 5698 7654 32_123-45-6789",
        "sort code 123-45-6789_1111otp:",
    ],
)
def test_folding_never_glues_a_value_to_its_neighbour(text: str) -> None:
    """#504 review: each round reads the text as well as the view."""
    out = _stable(text)
    assert "4111111" not in out and "45-6789" not in out, out


# Format characters (invisible operators, bidi controls, the Arabic letter
# mark), combining marks, a variation selector and a tag, Hangul fillers, the
# braille blank: gone in the view.
_MORE_INVISIBLE = [
    chr(c)
    for c in (
        *(0x2061, 0x2064, 0x034F, 0x061C, 0x200E, 0x200F, 0x202A, 0x202E, 0x2066),
        *(0xFE0F, 0xE0020, 0x0301, 0x115F, 0x3164, 0xFFA0, 0x2800),
    )
]
# Line and paragraph separators, next-line, vertical tab, form feed, a lone
# carriage return: a space. Hyphenation point, middle dot, modifier minus,
# hyphen bullet: a dash.
_MORE_SEPARATORS = [chr(c) for c in (0x2028, 0x2029, 0x85, 0x0B, 0x0C, 0x0D)] + [
    chr(c) for c in (0x2027, 0xB7, 0x2D7, 0x2043)
]


@pytest.mark.parametrize(
    "ch", _MORE_INVISIBLE + _MORE_SEPARATORS, ids=lambda c: f"U{ord(c):04X}"
)
def test_more_invisible_characters_and_separators(ch: str) -> None:
    out = _stable("card " + ch.join(_CARD_GROUPS_4))
    assert "1111" not in out, out
    out = _stable("ssn: 123" + ch + "45" + ch + "6789")
    assert "6789" not in out, out
    if ch in _MORE_INVISIBLE:
        assert "2913" not in _stable("Your code is 48" + ch + "2913")


def test_findings_and_markers_apply_to_the_original_text() -> None:
    card = _ZWSP.join(_CARD_GROUPS_4)
    text = f"{_NBSP}x {card} y {chr(0xFB01)}"  # an NBSP before, a ligature after
    result = redact(text)
    [found] = result.findings
    assert text[found.start : found.end] == card
    assert result.text == f"{_NBSP}x {marker('CARD')} y {chr(0xFB01)}"


@pytest.mark.parametrize(
    "text",
    [
        "Meeting at 10" + _EN + "12 in room 4" + _THIN + "B",
        "Totals:    1200    3400    5600",
        "- 5 apples\n- 3 pears\n- 12 plums",
        "version 1.2.3 released 2026.12.08",
        "version 123.45.6789",
        "phone 555" + _NBSP + "123" + _NBSP + "4567",
        "123 45 6789 is a ticket number",
        "Price " + "".join(chr(0xFF11 + i) for i in range(3)) + " yen",
        chr(0x4F60) + chr(0x597D) + chr(0xFF0C) + chr(0x4E16) + chr(0x754C),
        chr(0x1F468) + chr(0x200D) + chr(0x1F469) + chr(0x200D) + chr(0x1F467) + " hi",
        "file_2024_0001.txt and snake_case_name",
    ],
)
def test_ordinary_text_with_odd_characters_is_left_alone(text: str) -> None:
    assert redact(text).findings == ()


@pytest.mark.parametrize(
    "text",
    [
        "Exp 05/27" + _ZWSP + _NBSP.join(_CARD_GROUPS_4),
        "Qty 2" + _ZWSP + _EN.join(_CARD_GROUPS_4),
        _NBSP.join(_CARD_GROUPS_4) + _ZWSP + "2027",
        "Ref 7" + chr(0x2060) + _THIN.join(["3782", "822463", "10005"]),
    ],
)
def test_an_invisible_character_never_glues_a_neighbour_onto_a_card(text: str) -> None:
    """#504 re-review: with odd separators only the view sees the card, and
    there the dropped character glued the neighbour on. The view is also
    read with a space for it."""
    out = _stable(text)
    assert marker("CARD") in out and "1111" not in out and "822463" not in out, out


@pytest.mark.parametrize("text", ["Type 1 2 3 4 5", "Enter 1 2 3 4 for the floor"])
def test_digits_one_at_a_time_after_a_verb_are_not_a_code(text: str) -> None:
    assert redact(text).findings == ()


# --- #504 lows: code chains past markers and lines; 2-digit card groups ---------------


def _luhn_three_codes() -> list[str]:
    """Three six-digit codes that together pass the card checksum."""
    head = "48291355120777331"
    digits = next(head + d for d in "0123456789" if luhn_valid(head + d))
    return [digits[:6], digits[6:12], digits[12:]]


@pytest.mark.parametrize(
    "template",
    [
        "OTP {0}, {card}, {card} or {1}",  # (a): two markers past the window
        "OTP {0} or\n{1} or\n{2}",  # (c): one code per line, text after each
        "otp\n{0}\n{1}\n{2} (ref 12)",  # (c): the last one with text after it
    ],
)
def test_every_code_in_a_chain_is_redacted(template: str) -> None:
    codes = _codes(3)
    card = "4111" + "1111" * 3
    out = _stable(template.format(*codes, card=card))
    assert not any(c in out for c in codes), out


@pytest.mark.parametrize("word", ["Your code:", "Your backup codes:"])
def test_codes_one_per_line_after_ones_that_pass_luhn_together(word: str) -> None:
    """(c): three codes one per line can pass Luhn and become one card
    marker; the codes after it are still taken."""
    codes = [*_luhn_three_codes(), *_codes(9)]
    out = _stable(word + "\n" + "\n".join(codes))
    assert marker("CARD") in out and not any(c in out for c in codes), out


@pytest.mark.parametrize("shape", [(4, 4, 4, 2, 2), (4, 2, 6, 4), (4, 4, 2, 4, 2)])
def test_a_card_with_a_group_of_two_next_to_a_number(shape: tuple[int, ...]) -> None:
    """(b): the chain rule stopped at any group shorter than three."""
    digits, parts = "4111" + "1111" * 3, []
    for n in shape:
        parts.append(digits[:n])
        digits = digits[n:]
    assert _stable(f"qty 2 {' '.join(parts)} ok") == f"qty {marker('CARD')} ok"


@pytest.mark.parametrize("sep", ["\n", "\n- "])
def test_an_amex_one_group_per_line_is_still_a_card(sep: str) -> None:
    amex = sep.join(["3782", "822463", "10005"])
    assert marker("CARD") in _stable(f"card {amex}")


@pytest.mark.parametrize(
    "text",
    [
        "OTP settings updated.\n\nThanks, 2024 team",
        "The OTP feature ships in Q3\nSee the 2024 roadmap",
        "Order 1234 5678 90 12 shipped",
    ],
)
def test_ordinary_text_near_the_chain_rules_is_left_alone(text: str) -> None:
    assert redact(text).findings == ()


@pytest.mark.parametrize(
    "text",
    [
        "Your verification code is below.\nOrder 12345678",
        "otp is ready\nRoom 12345",
    ],
)
def test_a_code_word_reaches_the_next_line_only_for_the_code(text: str) -> None:
    """#504 review: a line break anywhere in the 20 characters took the
    first number on the next line, whatever came before it."""
    assert redact(text).findings == ()


@pytest.mark.parametrize("cut", ["\n\n", "\n\nThanks.\n"])
def test_the_sweep_stays_near_the_chain(cut: str) -> None:
    """#504 review: past 8 rounds every digit run in the text was swept,
    so an email that listed backup codes lost its dates and totals too."""
    codes = _codes(12)
    tail = "Generated on 2026-12-08. Order 12345678, total 4599."
    out = _stable("Your backup codes:\n" + "\n".join(codes) + cut + tail)
    assert not any(c in out for c in codes) and out.endswith(tail), out


def test_a_long_chain_after_one_code_word_is_still_swept() -> None:
    codes = _codes(30)
    out = _stable("otp " + ", ".join(codes) + ".")
    assert not any(c in out for c in codes), out


@pytest.mark.parametrize(
    "groups", [("37828", "22463", "10005"), ("411111", "111111", "1111")]
)
@pytest.mark.parametrize(
    "before",
    [
        "",
        "Card on file:\n",
        "PIN changed. Card:\n",
        "Card (PIN 4411):\n",
        "Your code is 482913\nCard:\n",
        "Promo code SAVE10 applied. Pay with ",
    ],
)
def test_a_card_one_long_group_per_line_is_a_card(
    groups: tuple[str, ...], before: str
) -> None:
    """#504 reviews: a codes-per-line check rejected these 5-5-5 and 6-6-4
    cards, which main caught, and after a code word left them in plain
    text. A card split across lines is a card, as on main."""
    out = _stable(before + "\n".join(groups))
    assert out.endswith(marker("CARD")) and groups[1] not in out, out


def test_an_indented_chain_of_codes_takes_bounded_rounds() -> None:
    """#504 review: codes indented past the sweep's reach were taken one per
    round. Spaces don't count toward the reach, and a full sweep caps it."""
    codes = _codes(300)
    text = "OTP " + ("\n" + " " * 30).join(codes)
    began = time.perf_counter()
    out = _stable(text)
    assert not any(c in out for c in codes)
    assert time.perf_counter() - began < 2.0


def test_the_sweep_starts_only_from_code_markers() -> None:
    """#504 review: a card marker in a later paragraph started the sweep,
    and every number around it went."""
    codes = _codes(12)
    card = "4111" + "1111" * 3
    tail = f"Paid with {card} on 12/08, total 450 USD, 3 items, ref 99812"
    out = _stable("OTP " + " or ".join(codes) + "\n\n" + tail)
    assert not any(c in out for c in codes)
    assert out.endswith(
        f"Paid with {marker('CARD')} on 12/08, total 450 USD, 3 items, ref 99812"
    ), out


# --- #504 review of #521: tabs, cards one group per line, control characters -------

_CARD_16 = "4111" + "1111" * 3
_AMEX = "3782" + "822463" + "10005"
_CARD_15 = next(
    "4" + "1" * 13 + d for d in "0123456789" if luhn_valid("4" + "1" * 13 + d)
)


def _split(digits: str, shape: tuple[int, ...]) -> list[str]:
    out = []
    for n in shape:
        out.append(digits[:n])
        digits = digits[n:]
    return out


_SHAPES_16 = [(4, 2, 6, 4), (4, 4, 2, 4, 2), (4, 4, 4, 2, 2), (4, 4, 4, 4)]


@pytest.mark.parametrize("shape", _SHAPES_16)
@pytest.mark.parametrize("before", ["code ", "pin ", "otp ", "Your code:\n", "card "])
@pytest.mark.parametrize("sep", ["\t", " \t", "\t\t"])
def test_a_card_with_tabs_after_a_code_word(
    shape: tuple[int, ...], before: str, sep: str
) -> None:
    """A tab after a group isn't the end of a code: the guard read only a
    space, and the view didn't fold a single tab."""
    out = _stable(before + sep.join(_split(_CARD_16, shape)))
    assert not any(c.isdigit() for c in out), out


@pytest.mark.parametrize(
    "digits,shape",
    [(_CARD_16, s) for s in _SHAPES_16]
    + [(_AMEX, (4, 6, 5)), (_CARD_15, (4, 4, 4, 3))],
)
@pytest.mark.parametrize(
    "before", ["", "qty 2 ", "qty 2\n", "Room 12\n", "Total: 3\n- "]
)
def test_a_card_one_group_per_line_after_a_number(
    digits: str, shape: tuple[int, ...], before: str
) -> None:
    """A line break joined a chain only after a group of four or eight."""
    text = before + "\n".join(_split(digits, shape))
    out = _stable(text)
    assert sum(c.isdigit() for c in out) <= sum(c.isdigit() for c in before), out


_CONTROLS = {
    "NUL": chr(0),
    "SOH": chr(1),
    "BS": chr(8),
    "DEL": chr(0x7F),
    "C1": chr(0x81),
    "C1 last": chr(0x9F),
    "object": chr(0xFFFC),
    "spacing mark": chr(0x0903),
    "tab": "\t",
}


@pytest.mark.parametrize("sep", _CONTROLS.values(), ids=_CONTROLS.keys())
def test_control_characters_between_digits(sep: str) -> None:
    """NUL, DEL, C1 controls, U+FFFC and spacing marks between every digit
    or group hid the value: the view now drops them (a tab reads as a
    space)."""
    for text in (
        "card " + sep.join(_CARD_16),
        "card " + sep.join(_split(_CARD_16, (4, 4, 4, 4))),
        "Your code is " + sep.join("482913"),
        "SSN " + sep.join(["123", "45", "6789"]),
    ):
        out = _stable(text)
        assert not any(c.isdigit() for c in out), out
    if sep != "	":  # "123 -45-6789" isn't an SSN shape
        out = _stable("SSN 123" + sep + "-45-6789")
        assert not any(c.isdigit() for c in out), out


@pytest.mark.parametrize(
    "text",
    [
        "Devanagari " + chr(0x0915) + chr(0x0903) + " word 12",
        "Total\n12\n4\n1999",
        "line" + chr(0) + "one\nline two 2024",
    ],
)
def test_ordinary_text_with_controls_and_short_columns(text: str) -> None:
    assert redact(text).findings == ()


@pytest.mark.parametrize(
    "text,kept",
    [
        ("code 6011\t1111\n11111117\n- 3", "3"),
        ("code 6011 1111\n11111117\n3", "3"),
        ("OTP 4111 1111 11 1111 11\n12", "12"),
        ("OTP 4111 1111 1111 11 11\n12", "12"),
    ],
)
def test_a_code_rule_never_takes_one_group_of_a_card(text: str, kept: str) -> None:
    """#504 review of #521: a code rule took one group or line of a card as
    a code, and the chain rule then left the rest. A card found through
    spans taken as codes replaces them."""
    out = _stable(text)
    assert sum(c.isdigit() for c in out) <= len(kept), out


@pytest.mark.parametrize(
    "sep",
    [
        chr(0xE000),
        chr(0xF0000),
        chr(0x0378),
        chr(0xFFFD),
        chr(0x0640),
        chr(0x30FB),
        chr(0x0F0B),
    ],
    ids=[
        "private use",
        "private use B",
        "unassigned",
        "FFFD",
        "tatweel",
        "katakana dot",
        "tsheg",
    ],
)
def test_more_hidden_separators(sep: str) -> None:
    out = _stable("card " + sep.join(_CARD_16))
    assert not any(c.isdigit() for c in out), out


def test_number_tables_are_not_read_across_rows() -> None:
    """#504 review of #521: two numbers a row, read across rows, made cards
    of random tables (47% of 5-row tables), and a column of postal codes
    doubled its rate. Neither is redacted more than before #521."""
    assert (
        redact("54\t74263\n33\t79667\n93\t17025\n12\t33916\n31\t92162").findings == ()
    )
    assert redact("10001\n94103\n60614\n30301").findings == ()


@pytest.mark.parametrize(
    "text", ["code 25833092\n80645\n542622 sent", "code 25833092\n80645\n5426"]
)
def test_codes_after_a_card_read_through_codes_are_still_taken(text: str) -> None:
    """#504 review: a card found through code spans became a CARD marker,
    and the code after it lost the "OTP" the next round reads."""
    out = _stable(text)
    assert not any(c.isdigit() for c in out), out


def test_a_column_of_six_digit_ids_is_not_read_as_a_card() -> None:
    """#504 review: three 6-digit lines that pass Luhn together (6-6-6) are
    a column of ids, not a card grouping, when the line-joining read finds
    them (lines 2-4 here; the CARD rule reads only the first three)."""
    head = "100001" + "110002" + "12000"
    last = next("12000" + d for d in "0123456789" if luhn_valid(head + d))
    first = next(
        f"20000{d}" for d in "0123456789" if not luhn_valid(f"20000{d}100001110002")
    )
    ids = [first, "100001", "110002", last]
    assert redact("\n".join(ids)).findings == ()


# --- #522: a card after a PIN or password word, split by " - " ---------------------


@pytest.mark.parametrize(
    "digits,shape",
    [
        (_CARD_16, (4, 2, 6, 4)),
        (_CARD_16, (4, 4, 4, 4)),
        (_CARD_16, (4, 4, 2, 4, 2)),
        (_AMEX, (4, 6, 5)),
    ],
)
@pytest.mark.parametrize(
    "word", ["pin ", "PIN: ", "passcode ", "password ", "pwd ", "Password: ", "pin is "]
)
@pytest.mark.parametrize("sep", [" - ", "  -  ", " -", "- "])
def test_a_card_after_a_password_word_split_by_dashes(
    digits: str, shape: tuple[int, ...], word: str, sep: str
) -> None:
    """The PASSWORD rule took the first group alone as the PIN, and its span
    split the card's chain: 4-12 digits stayed. The second card retry now
    reads through password spans as it does through code spans."""
    out = _stable(word + sep.join(_split(digits, shape)) + " thanks")
    assert not any(c.isdigit() for c in out), out


def test_a_card_the_same_span_as_the_password_it_replaces_keeps_its_marker() -> None:
    """#522 fuzz: a card span equal to the password span it replaced was
    dropped with it, and nothing was left redacted."""
    out = _stable("Password:- password - 25- pin -48412393-51144 - ")
    assert "48412393" not in out and "51144" not in out, out


@pytest.mark.parametrize(
    "text",
    [
        "PIN reset - see page 12 - 2024 guide",
        "password policy - 12 characters - 3 tries",
    ],
)
def test_password_words_near_short_numbers_are_left_alone(text: str) -> None:
    assert redact(text).findings == ()


@pytest.mark.parametrize(
    "text",
    [
        "pwd Xy7 - 4111 - 1111 - 1111 - 11 - 11 is your code",
        "password ab9 - 4111 - 1111 - 1111 - 11 - 11 is your code",
        "pin Xy7 - 4111 - 11 - 111111 - 1111 is your code",
    ],
)
def test_a_password_glued_to_letters_never_hides_a_card_the_codes_pass_finds(
    text: str,
) -> None:
    """#522 review: read through "Xy7", a chain starts at its digit and takes
    no group of two, so the card the codes' pass found was lost. The
    passwords' pass runs after the codes' pass and only adds."""
    out = _stable(text)
    assert not any(c.isdigit() for c in out.split("pwd")[-1].replace("Xy7", "")), out
    assert "4111" not in out and "1111" not in out, out


def test_a_card_read_through_a_pin_keeps_the_code_chain_going() -> None:
    """#522 review: a card that replaced a PIN of digits became a PASSWORD
    marker, and the value the "OTP" markers' chain reached on main stayed."""
    out = _stable("passcode  3704 - 298733 - 96678- password   -  718980  -  ")
    assert "718980" not in out and "298733" not in out, out


@pytest.mark.parametrize(
    "text",
    [
        "passcode-5260 - 5235 - 4365 - 0711098 -pwd - 4288  -  38436132"
        "  -  9  -  52 -075454\n",
        "pwd-436165\n664259\n707\n- 6011\t7889\t6271\t282\n5611128 ",
        "passcode ab9-4828\n0847\n351600\n99289\n- 6011\n14-4899\n- 23435 - -553453- ",
    ],
)
def test_the_password_read_never_leaves_what_the_rounds_without_it_take(
    text: str,
) -> None:
    """#522 reviews: run alone, the read through passwords changed what later
    rounds saw and left digits the rounds without it took. Now it runs as a
    second fixed point, and the union is kept."""
    out = _stable(text)
    for value in ("4288", "38436132", "5611128", "99289"):
        assert value not in out or value not in text, out


# #527: a line break with a dash before or after it, one group per line.
_DASH_BREAKS = ["-\n", "- \n", " -\n", " - \n", "-\r\n", "\n-", "\n -", "-\n "]


@pytest.mark.parametrize("sep", _DASH_BREAKS)
@pytest.mark.parametrize(
    "digits, shape",
    [
        (_CARD_16, (4, 4, 4, 4)),
        (_CARD_16, (4, 2, 6, 4)),
        (_CARD_16, (8, 8)),
        (_AMEX, (4, 6, 5)),
        (_CARD_15, (4, 4, 4, 3)),
    ],
)
@pytest.mark.parametrize("before", ["", "pin ", "card: ", "see "])
def test_a_card_one_group_per_line_with_dashes_at_the_breaks(
    sep: str, digits: str, shape: tuple[int, ...], before: str
) -> None:
    """#527: "4111-\n1111-\n1111-\n1111" leaked whole, with or without a
    word before it: the CARD rule and the chains read a dash or a line break
    between groups, not both."""
    out = _stable(before + sep.join(_split(digits, shape)) + " thanks")
    assert not any(c.isdigit() for c in out), out


@pytest.mark.parametrize(
    "text",
    [
        "steps:\n1-\n2-\n3 done",
        "2024-\n12-\n31 report",
        "pages 12-\n34 and 56-\n78",
        "call 555-\n0100 today",
    ],
)
def test_short_numbers_with_dashes_at_line_ends_are_left_alone(text: str) -> None:
    """#527: the dash next to a line break joins groups only as a line break
    does; short numbers, dates and ranges are not cards."""
    assert _stable(text) == text


@pytest.mark.parametrize(
    "text, value",
    [
        ("ref 9014375976\n- 4276\n -5\nend 226-\n\n6521 thanks", "9014375976"),
        ("- 3864\n -43- \n047258\n575\n* 6011 9371\n- 6411 thanks", "047258"),
        ("pages 31126 -\n0386-97703189 59. Card:\n70\n-8043- thanks", "97703189"),
    ],
)
def test_the_dashed_reading_never_leaves_what_the_rounds_without_it_take(
    text: str, value: str
) -> None:
    """#527: run alone, the dashed reading made longer runs and other card
    stretches, and left values the rounds without it took. It is a stage on
    top of them, and the union is kept."""
    assert value not in _stable(text)


@pytest.mark.parametrize(
    "sep",
    [
        chr(0x2013) + "\n",  # en dash
        "\n" + chr(0x2013),
        chr(0x2212) + "\n",  # minus sign
        chr(0x2010) + "\n",  # hyphen
        chr(0xFF0D) + "\n",  # fullwidth hyphen-minus
        "-" + chr(0x200B) + "\n",  # zero-width space
        "\n" + chr(0x200B) + "-",
        "-" + chr(0xA0) + "\n",  # no-break space
        "\n" + chr(0xA0) + "-",
    ],
)
def test_a_dash_break_seen_only_in_the_normalised_view(sep: str) -> None:
    """#527 review: the rules also read a normalised view, where these read
    as a dash next to a line break. The dashed stage ran only for a
    dash-break in the text itself, so the recheck found the card."""
    out = _stable("card " + sep.join(["4111", "1111", "1111", "1111"]) + " ok")
    assert "1111" not in out, out


# #536: a dash on both sides of a break other than a line feed, or of a
# space, and the katakana long vowel mark written as a dash.
_LONG_VOWEL_MARK = chr(0x30FC)


@pytest.mark.parametrize(
    "sep",
    [
        "-\r-",
        "-" + chr(0x2028) + "-",  # line separator
        "-" + chr(0x2029) + "-",  # paragraph separator
        "-" + chr(0x85) + "-",  # next line
        "-\x0b-",  # vertical tab
        "-\x0c-",  # form feed
        " - - ",
        "- -",
        _LONG_VOWEL_MARK + "\n",
        "\n" + _LONG_VOWEL_MARK,
        _LONG_VOWEL_MARK,
    ],
)
@pytest.mark.parametrize(
    "digits, shape",
    [(_CARD_16, (4, 4, 4, 4)), (_AMEX, (4, 6, 5)), (_CARD_16, (4, 2, 6, 4))],
)
@pytest.mark.parametrize("before", ["", "card ", "pin "])
def test_a_card_with_a_dash_on_both_sides_of_a_break(
    sep: str, digits: str, shape: tuple[int, ...], before: str
) -> None:
    """#536: "card 4111-\r-1111-\r-..." leaked whole: the view reads the
    break as a space, and no gap took dash, space, dash."""
    out = _stable(before + sep.join(_split(digits, shape)) + " ok")
    assert not any(c.isdigit() for c in out), out


@pytest.mark.parametrize(
    "text",
    [
        "価格は1000円" + _LONG_VOWEL_MARK + "2000円です",
        "ラ" + _LONG_VOWEL_MARK + "メン 12" + _LONG_VOWEL_MARK + "34番",
        "コ" + _LONG_VOWEL_MARK + "ヒ" + _LONG_VOWEL_MARK + "\n2024年",
        "電話 03" + _LONG_VOWEL_MARK + "1234" + _LONG_VOWEL_MARK + "5678",
        "items - - 12 - - 2024 - - 7 pages",
    ],
)
def test_the_long_vowel_mark_in_japanese_text_is_left_alone(text: str) -> None:
    """#536: the mark reads as a dash only between digits, or between a
    digit and a line break; Japanese text and short numbers stay."""
    assert _stable(text) == text


@pytest.mark.parametrize(
    "sep",
    [
        _LONG_VOWEL_MARK + chr(0x2028),
        _LONG_VOWEL_MARK + " ",
        " " + _LONG_VOWEL_MARK,
        _LONG_VOWEL_MARK + chr(0x200B),
        chr(0x200B) + _LONG_VOWEL_MARK,
        _LONG_VOWEL_MARK + "\r",
        chr(0xFF70),  # the halfwidth form
        chr(0xFF70) + "\n",
    ],
)
def test_the_long_vowel_mark_next_to_a_space_or_any_break(sep: str) -> None:
    """#536 review: the mark was a dash only right between digits or next
    to "\n"/"\r"; a space, an invisible character or a line separator
    beside it, and its halfwidth form, still leaked."""
    out = _stable("card " + sep.join(["4111", "1111", "1111", "1111"]) + " ok")
    assert "1111" not in out, out


@pytest.mark.parametrize(
    ("text", "runs"),
    [
        ("PIN abc and password: Xy-z", False),  # passwords, no digit
        ("PIN ²³⁴ and password: x", False),  # superscripts: not Nd
        ("PIN ٤١١١ - 11 - 111111 - 1111", True),  # Arabic-Indic
        ("PIN \uff14\uff11\uff11\uff11 and password: x", True),  # fullwidth only
        ("pin 4111 - 11 - 111111 - 1111", True),  # #522's own case
    ],
)
def test_the_password_stage_runs_only_with_a_digit(
    text: str, runs: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#569: #522's password stage only lets the card retry read through
    password spans, so without a decimal digit it can't change anything and
    is skipped; any decimal digit (what a view reads as one) runs it."""
    import jarvis_guardian.dlp as dlp

    seen: list[bool] = []
    real = dlp._rounds

    def rounds(text: str, spans: Any, *, passwords: bool, dashes: int) -> Any:
        seen.append(passwords)
        return real(text, spans, passwords=passwords, dashes=dashes)

    monkeypatch.setattr(dlp, "_rounds", rounds)
    redact(text)
    assert any(seen) is runs
