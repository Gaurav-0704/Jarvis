"""Data-loss filter tests (issue #10).

Card numbers are the networks' published test numbers; the IBAN is the
standard documentation example. None are real accounts.
"""

from __future__ import annotations

from urllib.parse import quote

import pytest

from jarvis_guardian.dlp import (
    Ref,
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


@pytest.mark.parametrize(
    "text",
    [
        "PIN " * 40000,  # thousands of findings on one line
        "code " * 40000,  # a code word over and over, no newline
        "password" + " number is was to" * 3000 + " x",
        "bank " + "1-" * 20000,
        # Second review: a keyword then a long run of spaces and no value
        # (quadratic backtracking before the possessive quantifiers).
        "door code" + " " * 40000 + "x",
        "gate code" + " " * 40000,
        "passport" + " " * 40000,
        "ssn" + " " * 40000,
        "DL" + " " * 40000,
        "EIN" + " " * 40000,
        "password" + " " * 40000,
        "key" + " " * 40000,
        "alarm" + "　" * 40000,
    ],
)
def test_long_adversarial_text_stays_fast(text: str) -> None:
    """#155: the filter sees every email. These took seconds (quadratic)
    before the overlap check and the code-on-its-line rule were bounded; the
    limit is generous so CI noise can't fail it, but a quadratic return
    would."""
    import time

    start = time.perf_counter()
    redact(text)
    assert time.perf_counter() - start < 3.0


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
    assert "/magic-link-" in text  # the readable words stay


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
