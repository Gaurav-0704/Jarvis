"""Data-loss filter v0 (CLAUDE.md rule 9).

Redacts sensitive values before any LLM call, log line, audit entry or
outbound message:

* ``CARD``: 13-19 digit card numbers (spaces/dashes allowed) that pass the
  Luhn check, or, failing it, follow a card word or are grouped like a card
  (4-4-4-4, 4-6-5) (#464)
* ``IBAN``: IBANs in any case, with spaces or dashes, mod-97 checked; for
  the 76 countries in the IBAN table also length and shape checked, and cut
  at their length, so a group written right after one doesn't hide it; a
  failed candidate is retried from its next group, so a decoy doesn't either
* ``SSN``: US social security numbers (``123-45-6789``, or 9 digits after an
  SSN keyword, grouped by spaces, dots or dashes or not), excluding invalid
  ranges
* ``ACCOUNT``: account / routing / sort-code numbers after a keyword
* ``OTP``: one-time codes near an OTP keyword (either order)
* ``PASSWORD``: values after ``password``/``passcode``/``PIN`` keywords
* ``URL_TOKEN``: one-time tokens in URLs (password-reset, magic sign-in,
  verification links): token-named query and fragment values, and long
  path segments after a reset/sign-in/verify segment. The host stays.

The rules read the text and a normalised view of it (#504: Unicode spaces
and dashes folded, invisible characters dropped); findings and markers
apply to the original text.

Only the sensitive value is replaced (``[REDACTED:KIND]``); the keyword stays
so the text remains readable. Findings record kind and position, never the
value. Regex-based: it errs toward redacting. Known gaps are in
docs/security/dlp.md.

Free text only. Typed identifiers are :class:`Ref` values, which
:func:`redact_obj` passes through unchanged: an id like ``task:<uuid>``
isn't text that could hold a secret, and filtering it could turn part of
it into ``[REDACTED:...]`` and break provenance. ``Ref`` is a type, not a
text shape: callers mark id fields explicitly, and the constructor only
accepts grammars that can't carry a card, SSN, account number or OTP (no
free text, no digit runs outside UUIDs and dates).
"""

from __future__ import annotations

import bisect
import itertools
import re
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_NAME = r"[a-z][a-z_]{0,63}"
_DATE = r"\d{4}-\d{2}(?:-\d{2})?"
_REF = re.compile(rf"(?:{_NAME}:)*(?:{_UUID}|{_NAME}|{_DATE})")
# A model provider's request id (Anthropic: ``req_`` + base62). Mixed case
# and digits, so it gets its own kind and an extra rule: no run of 7+
# digits (a card is 13+, an SSN 9), so it can't carry those either.
_PROVIDER_REQUEST = re.compile(r"provider_request:req_[A-Za-z0-9]{8,64}")
_DIGIT_RUN = re.compile(r"\d{7,}")


class Ref(str):
    """A typed identifier field, such as ``task:<uuid>``, ``thread:main``,
    ``settings:kill_switch``, ``day:2026-11-25`` or a bare UUID.

    Accepted grammar: zero or more ``kind:`` prefixes (lowercase letters
    and ``_``), then a lowercase UUID, a lowercase name, or an ISO date; or
    ``provider_request:req_<8-64 letters and digits>`` with no run of 7 or
    more digits. Anything else raises ``ValueError``. That leaves no room for free text
    or the digit runs DLP looks for, so passing a ``Ref`` through
    unfiltered can't leak them.
    """

    __slots__ = ()

    def __new__(cls, value: object) -> Ref:
        text = str(value)
        provider = _PROVIDER_REQUEST.fullmatch(text) and not _DIGIT_RUN.search(text)
        if not (provider or _REF.fullmatch(text)):
            msg = "not a typed identifier"
            raise ValueError(msg)
        return super().__new__(cls, text)

    @classmethod
    def of(cls, kind: str, value: object) -> Ref:
        """``Ref(f"{kind}:{value}")``."""
        return cls(f"{kind}:{value}")

    @classmethod
    def or_text(cls, kind: str, value: str | None) -> Ref | str | None:
        """A ``Ref`` when ``value`` fits the grammar, else the plain string
        (which DLP then filters as free text). For ids from outside, such as
        provider request ids, that usually but not always fit."""
        if value is None:
            return None
        try:
            return cls.of(kind, value)
        except ValueError:
            return value


@dataclass(frozen=True)
class Finding:
    """One redaction: what kind and where (in the original text)."""

    kind: str
    start: int
    end: int


@dataclass(frozen=True)
class RedactionResult:
    """Redacted text plus what was found."""

    text: str
    findings: tuple[Finding, ...]

    @property
    def redacted(self) -> bool:
        """Whether anything was redacted."""
        return bool(self.findings)


def marker(kind: str) -> str:
    """Return the replacement token for ``kind``."""
    return f"[REDACTED:{kind}]"


def luhn_valid(digits: str) -> bool:
    """Luhn checksum over a string of digits."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = ord(ch) - 48
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


# The BBAN (the part after country and check digits) per country, as runs of
# n (digits), a (capital letters) and c (letters or digits), the IBAN
# registry's notation. Data from Presidio's ``iban_patterns.py`` (MIT,
# Copyright (c) Presidio Contributors; see THIRD_PARTY_LICENSES.md),
# converted from its regular expressions to this notation (#451). Four of its
# entries are short of the registry and are corrected here: MU (4a,19n,3a),
# PS (4a,21c), PT (21n) and QA (4a,21c).
_IBAN_BBAN: dict[str, str] = {
    "AD": "8n,12c",
    "AE": "19n",
    "AL": "8n,16c",
    "AT": "16n",
    "AZ": "4c,20n",
    "BA": "16n",
    "BE": "12n",
    "BG": "4a,6n,8c",
    "BH": "4a,14c",
    "BR": "23n,1a,1c",
    "BY": "4c,4n,16c",
    "CH": "5n,12c",
    "CR": "18n",
    "CY": "8n,16c",
    "CZ": "20n",
    "DE": "18n",
    "DK": "14n",
    "DO": "4a,20n",
    "EE": "16n",
    "EG": "25n",
    "ES": "20n",
    "FI": "14n",
    "FO": "14n",
    "FR": "10n,11c,2n",
    "GB": "4a,14n",
    "GE": "2c,16n",
    "GI": "4a,15c",
    "GL": "14n",
    "GR": "7n,16c",
    "GT": "24c",
    "HR": "17n",
    "HU": "24n",
    "IE": "4c,14n",
    "IL": "19n",
    "IQ": "4a,15n",
    "IS": "22n",
    "IT": "1a,10n,12c",
    "JO": "4a,22n",
    "KW": "4a,22c",
    "KZ": "3n,13c",
    "LB": "4n,20c",
    "LC": "4a,24c",
    "LI": "5n,12c",
    "LT": "16n",
    "LU": "3n,13c",
    "LV": "4a,13c",
    "LY": "21n",
    "MC": "10n,11c,2n",
    "MD": "20c",
    "ME": "18n",
    "MK": "3n,10c,2n",
    "MR": "23n",
    "MT": "4a,5n,18c",
    "MU": "4a,19n,3a",
    "NL": "4a,10n",
    "NO": "11n",
    "PK": "4c,16n",
    "PL": "24n",
    "PS": "4a,21c",
    "PT": "21n",
    "QA": "4a,21c",
    "RO": "4a,16c",
    "RS": "18n",
    "SA": "2n,18c",
    "SC": "4a,20n,3a",
    "SE": "20n",
    "SI": "15n",
    "SK": "20n",
    "SM": "1a,10n,12c",
    "TL": "19n",
    "TN": "20n",
    "TR": "5n,17c",
    "UA": "6n,19c",
    "VA": "18n",
    "VG": "4c,16n",
    "XK": "16n",
}
_BBAN_CLASS = {"n": "[0-9]", "a": "[A-Z]", "c": "[A-Z0-9]"}


def _bban_pattern(shape: str) -> re.Pattern[str]:
    return re.compile(
        "".join(f"{_BBAN_CLASS[run[-1]]}{{{run[:-1]}}}" for run in shape.split(","))
    )


_IBAN_SHAPE = {cc: _bban_pattern(shape) for cc, shape in _IBAN_BBAN.items()}


def iban_length(country: str) -> int | None:
    """An IBAN's length for ``country`` (two letters), or None if the
    country isn't in the table."""
    shape = _IBAN_BBAN.get(country.upper())
    if shape is None:
        return None
    return 4 + sum(int(run[:-1]) for run in shape.split(","))


def iban_valid(raw: str) -> bool:
    """ISO 13616 mod-97 check; for a country in the table, also its length
    and the shape of its BBAN."""
    iban = re.sub(r"[ \u00a0-]", "", raw).upper()
    if not 15 <= len(iban) <= 34:
        return False
    shape = _IBAN_SHAPE.get(iban[:2])
    if shape is not None and not shape.fullmatch(iban[4:]):
        return False
    rearranged = iban[4:] + iban[:4]
    numeric = "".join(str(int(c, 36)) for c in rearranged)
    return int(numeric) % 97 == 1


def aba_valid(digits: str) -> bool:
    """US routing (ABA) number checksum: weights 3, 7, 1 over nine digits."""
    if len(digits) != 9 or not digits.isdigit():
        return False
    total = sum(int(d) * w for d, w in zip(digits, (3, 7, 1) * 3, strict=True))
    return total % 10 == 0


def _ssn_valid(area: str, group: str, serial: str) -> bool:
    return (
        area not in {"000", "666"}
        and not area.startswith("9")
        and group != "00"
        and serial != "0000"
    )


def _ssn_parts(digits: str) -> tuple[str, str, str]:
    """Area, group and serial of a 9-digit SSN."""
    return digits[:3], digits[3:5], digits[5:]


# (kind, pattern, group-to-redact, validator(match) -> bool)
_Validator = Callable[[re.Match[str]], bool]


def _digits(m: re.Match[str], group: int = 0) -> str:
    return re.sub(r"\D", "", m.group(group))


_KW_SEP = r"[\s:#=.-]{0,4}"

# #155: ordinary words that follow a password or PIN keyword without being
# a value ("password reset email", "password manager", "PIN pad").
_NOT_A_SECRET = frozenset(
    {
        "reset",
        "resets",
        "manager",
        "managers",
        "reminder",
        "reminders",
        "change",
        "changes",
        "changed",
        "expired",
        "expires",
        "expiry",
        "strength",
        "policy",
        "policies",
        "hint",
        "hints",
        "field",
        "fields",
        "protected",
        "protection",
        "recovery",
        "pad",
        "pads",
        "prompt",
        "screen",
        "page",
        "form",
        "request",
        "requests",
        "email",
        "emails",
        "rules",
        "requirements",
        "update",
        "updated",
        "again",
        "later",
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "your",
        "you",
        "numbers",
    }
)

# Ours, "[REDACTED:KIND]", or the log redactor's bare "[REDACTED]".
_MARKER = re.compile(r"\[REDACTED(?::[A-Z_]+)?\]")
# #458: "]" then only markers: what follows a keyword that is a marker's kind.
_ONLY_MARKERS = re.compile(r"\](?:\[REDACTED(?::[A-Z_]+)?\])*[.,;:!?)>'\"]*")
# Code words after which a year-shaped value may still be a code.
_CODE_WORD = re.compile(r"(?i)(?:code|otp|pin|passcode)\b")
_CODE_NOUN = re.compile(r"(?i)\b(?:code|pin|combination)\b")
_CODE_NOUN_ANY = re.compile(r"(?i)\b(?:code|otp|pin|passcode|password)\b")


# The keyword's own token is a URL: a scheme anywhere before it, or a host.
_URL_HEAD = re.compile(r"(?i)(?:\S*://|www\.)")
_TOKEN_TAIL = re.compile(r"(\S{0,300})\Z")


# Words that carry on a sentence after a link, never a password (#458).
_SENTENCE_WORDS = frozenset(
    {
        "then", "and", "or", "to", "for", "here", "below", "above", "now",
        "if", "when", "which", "where", "with", "from", "on", "in", "at",
        "please", "instead", "again", "first", "next", "later", "soon",
        "page", "link", "and/or",
    }
)  # fmt: skip


def _word_after_a_url(m: re.Match[str]) -> bool:
    """#458: "https://example.com/reset-password then /help": a password
    word joined into a link's path ("reset-password", "forgot_password")
    followed by a word that carries on the sentence.

    Narrow on purpose (#458 review): only the words in ``_SENTENCE_WORDS``,
    after a space, with no ":" or "=". "https://x.com/password fluffybunny"
    and "/reset-password Hunter22!" are still redacted.
    """
    text, start = m.string, m.start()
    if start == 0 or text[start - 1] not in "-_":
        return False
    head = _TOKEN_TAIL.search(text, max(0, start - 300), start)
    if head is None or not _URL_HEAD.match(head.group(1)):
        return False
    gap = text[start : m.start(1)]  # the keyword and what follows it
    word = m.group(1).lower().rstrip(".,;:!?)")
    return (
        ":" not in gap
        and "=" not in gap
        and any(ch.isspace() for ch in gap)
        and word in _SENTENCE_WORDS
    )


def _is_marker(value: str) -> bool:
    """Whether ``value`` is exactly one marker (trailing punctuation aside).
    A value that only starts with one ("[REDACTED:X]hunter2") is not."""
    return _MARKER.fullmatch(value.rstrip(".,;:!?)'\"")) is not None


# Versions, quarters and years: "v2.1", "v2.0-beta", "Q3-2026", "2026",
# "2026-redesign". Ordinary words in logs and drafts, not secrets.
_NOT_SECRET_SHAPE = re.compile(
    # Only release words after a version, so "1.0-Tr0ub4dor-3" is still a
    # value. Accepted trade-off: a password that *is* a quarter or a year
    # plus a lower-case word ("Q3-2026", "2026-hunter") is not caught here.
    r"(?i:v?\d+(?:\.\d+)+(?:[-+.]?(?:alpha|beta|rc|dev|pre|final|lts)\d*)?"
    r"|v\d+(?:[-+.]?(?:alpha|beta|rc|dev|pre|final|lts)\d*)?"
    r"|q[1-4][-/ ]?(?:19|20)?\d\d)"
    r"|(?:19|20)\d\d(?:[-/][a-z]+)?"
)
_YEAR = re.compile(r"(?:19|20)\d\d")


def _not_year(value: str) -> bool:
    """A four-digit value that is not a year ("Enter 2026 in the field")."""
    return _YEAR.fullmatch(value) is None


# Not an account number, in a sentence about a bank: dates ("25 12 2026",
# "2026-12-24", "20261224"), phone numbers ("020 7946 0958") and numbers
# introduced as a reference, order, invoice, phone or case number.
_DATE_RUN = re.compile(
    r"(?:0?[1-9]|[12]\d|3[01])[ -](?:0?[1-9]|1[0-2])[ -](?:19|20)\d\d"
    r"|(?:19|20)\d\d[ -]?(?:0[1-9]|1[0-2])[ -]?(?:0[1-9]|[12]\d|3[01])"
)
_PHONE_RUN = re.compile(r"0\d{2,4}[ -]\d{3,4}[ -]\d{3,4}|\d{3}[ -]\d{3}[ -]\d{4}")
# Only right before the number ("ref 98765432", "order: 87654321"), so
# "Bank call: 12345678901" is still an account.
_NOT_ACCOUNT_CONTEXT = re.compile(
    r"(?i)\b(?:ref(?:erence)?|order|invoice|ticket|case|tracking|phone|tel"
    r"|telephone|mobile|fax|date)\b(?:\s*(?:no\.?|number|#|id))?\s*[:#]?\s*$"
)
_INTL_PREFIX = re.compile(r"\+\d{1,3}[ -]?$")


# Amounts and quantities, not account numbers: "transfer 25000000 shares",
# "a deposit of $25000000", "wire 15000000 USD".
_QUANTITY_AFTER = re.compile(
    r"(?i)\s*(?:shares?|units?|stocks?|options?|dollars?|usd|eur|euros?|gbp"
    r"|pounds?|inr|rupees?|rs\.?|yen|jpy|aud|cad|chf|cents?|items?|people"
    r"|steps?|words?|points?|miles?|km|kg|tons?|times|users?|records?|rows?"
    r"|bytes?|transactions?|payments?|customers?|invoices?|orders?|tickets?"
    r"|calories|minutes?|hours?|days?)\b"
)
_AMOUNT_BEFORE = re.compile(r"(?i)(?:[$€£₹¥]|\b(?:of|amount|total|sum|worth))\s*$")
_CODE_VERB = re.compile(r"(?i)(?:verification|verify|enter|type|disarm|keypad)\b")
# Code shapes that count after a verb ("enter 381-204"). Not one digit at a
# time: "Type 1 2 3 4 5" is a sequence (#504 review); after a code noun it
# counts ("code 4 8 2 9 1 3").
_GROUPED = re.compile(r"\d{3}[ -]\d{3}|\d{2} \d{2} \d{2}|\d(?:-\d){3,7}")


def _grouped_code(m: re.Match[str]) -> bool:
    """The grouped-code rule's check. After a code noun (code, OTP, PIN,
    passcode) any 4-8 digits; after a verb (enter, verify, type, disarm,
    keypad) only a code-shaped group ("Enter 381-204 on the page") or a code
    noun in between, so "verify the 15000 invoice" and "enter 5000 steps"
    stay. A year only after a code noun (birth years are common PINs)."""
    value = m.group(1)
    if len(_digits(m, 1)) < 4 or _code_of_another_kind(m):
        return False
    between = m.string[m.start() : m.start(1)]
    if _CODE_VERB.match(between) and not (
        _GROUPED.fullmatch(value)
        or _CODE_NOUN_ANY.search(between)
        # A bare 6-8 digit number after "enter" or "verify" is a code
        # ("Enter 552913"), unless it is an amount or a quantity.
        or (
            len(value) >= 6
            and value.isdigit()
            and not _QUANTITY_AFTER.match(m.string, m.end(1))
            and not _AMOUNT_BEFORE.search(between)
        )
    ):
        return False
    return _not_year(value) or _CODE_WORD.match(between) is not None


def _bank_run_is_account(m: re.Match[str]) -> bool:
    """Whether the digit run in a banking sentence is an account number."""
    value = m.group(1)
    if _DATE_RUN.fullmatch(value) or _PHONE_RUN.fullmatch(value):
        return False
    if _QUANTITY_AFTER.match(m.string, m.end(1)):
        return False
    before = m.string[max(m.start(), m.start(1) - 40) : m.start(1)]
    return not (
        _NOT_ACCOUNT_CONTEXT.search(before)
        or _INTL_PREFIX.search(before)
        or _AMOUNT_BEFORE.search(before)
    )


# Codes that are not secrets: "postal code 10115", "error code 404".
_OTHER_CODES = re.compile(
    r"(?i)\b(?:postal|zip|post|area|country|dial|promo|promotional|discount"
    r"|coupon|voucher|error|status|http|exit|return|tax|product|item|sku"
    r"|reference|ref)\s+$"
)


def _code_of_another_kind(m: re.Match[str]) -> bool:
    """Whether the code word in ``m`` is a postal, error, promo... code."""
    return bool(_OTHER_CODES.search(m.string[max(0, m.start() - 16) : m.start()]))


def _alnum(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", value)


def _secret_like(value: str) -> bool:
    """A value that looks like a secret rather than a word: it has a digit
    or a symbol inside it, and isn't already a marker or a plain word."""
    core = value.strip(".,;:!?)(]['\"")
    if (
        len(core) < 4
        # #458: before the brackets are stripped, "[REDACTED:PASSWORD]"
        # (a credential pair already redacted) is a marker, not a value.
        or _is_marker(value.strip(".,;:!?)('\""))
        or _is_marker(core)
        or core.lower() in _NOT_A_SECRET
        or _NOT_SECRET_SHAPE.fullmatch(core)
    ):
        return False
    return any(ch.isdigit() for ch in core) or any(not ch.isalnum() for ch in core)


# #464: a card number with a typo (or a made-up check digit) is still a card
# number to whoever reads it. Without a valid Luhn check it counts when it is
# grouped like a card (4-4-4-4, 4-6-5) with no more digit groups around it,
# or when a card word comes just before it. Not the everyday words "credit",
# "visa", "cc" or "pan" (#464 review: "cc: bob, order 1234...").
_CARD_WORD = re.compile(
    r"(?i)\b(?:cards?|master ?card|amex|american express|cvv|cvc)\b"
)
_CARD_WORD_REACH = 25  # characters before the number
_CARD_GROUPS = re.compile(r"\d{4}([ -])\d{4}\1\d{4}\1\d{4}|\d{4}([ -])\d{6}\2\d{5}")
# A digit group or a marker right next to it: a marker stands for what was
# there on the first pass (digits, an IBAN, a code), so both passes agree.
_MORE_GROUPS_AFTER = re.compile(r"[ -](?:\d|\[REDACTED)")
_MORE_GROUPS_BEFORE = re.compile(r"(?:\d|\])[ -]\Z")


def _card_like(m: re.Match[str]) -> bool:
    if luhn_valid(_digits(m)):
        return True
    text, start, end = m.string, m.start(), m.end()
    if (start > 0 and text[start - 1].isalnum()) or (
        end < len(text) and text[end].isalnum()
    ):
        return False  # part of a code ("1Z9999..."), not a number on its own
    if (
        _CARD_GROUPS.fullmatch(m.group(0))
        and not _MORE_GROUPS_AFTER.match(text, end)
        and not _MORE_GROUPS_BEFORE.search(text, max(0, start - 2), start)
    ):
        return True
    # A card word just before it, with no digits or markers in between. A
    # marker's own kind ("[REDACTED:CARD]") is not a card word: markers are
    # blanked first. Nothing redacted in between, so a long value replaced by
    # a short marker can't bring the word closer on the second pass (#464
    # review).
    lo = max(0, start - _CARD_WORD_REACH)
    window = text[max(0, lo - 40) : start]
    window = _MARKER.sub(lambda t: " " * len(t.group(0)), window)
    window = re.sub(r"^[A-Z_:]*\]", "", window)  # a marker cut by the window
    words = list(_CARD_WORD.finditer(window[-(start - lo) :] if start > lo else ""))
    if not words:
        return False
    between = text[start - (start - lo) + words[-1].end() : start]
    return not any(ch.isdigit() for ch in between) and "[REDACTED" not in between


# #473: a Luhn-valid card next to other numbers ("qty 2 4111 1111 1111 1111",
# "Visa 4111111111111111 05 2027", "DE89 4111 ...") is one long digit run to
# the CARD rule, which fails Luhn on the whole run. After every rule, the
# digit groups the rules left are chained (up to three spaces or tabs, a dash,
# or a line break after a group of four or eight; anything redacted breaks it,
# as its marker does on the recheck). A chain is redacted whole when some
# stretch of it is card-shaped (one group of 13-19 digits, or two to five
# adjacent groups of 13-19 digits in all: 4-4-4-4, 4-6-5, Diners 4-6-4, 4-8-4,
# 8-8, #473 re-review) and Luhn-valid. Whole, so its neighbours can't form a
# new number on the recheck: over-redaction rather than a leak (#473
# review). Luhn-valid digits glued to letters count, as in the CARD rule.
_DIGIT_GROUP = re.compile(r"[0-9]+")
_CHAIN_GAP = re.compile(r"[ \t]{1,3}|[ \t]*-[ \t]*|[ \t]*\r?\n[ \t]*")
# #527: with ``dashes``, a line break with a dash before or after it
# ("4111-\n1111-\n...") joins as a line break does, with the same limits
# (see :func:`_fixed_point`).
_CHAIN_GAP_DASHED = re.compile(
    r"[ \t]{1,3}|[ \t]*-[ \t]*|[ \t]*(?:-[ \t]*)?\r?\n[ \t]*(?:-[ \t]*)?"
)
# A dash next to a line break: the only text the #527 reading changes.
_DASH_BREAK = re.compile(r"-[ \t]*\r?\n|\n[ \t]*-")
# #536: with ``dashes`` at _DASHES_ALL, also a dash on both sides of a space
# ("4111 - - 1111 - - ..."), which is also what a dash on both sides of a
# lone carriage return, a line or paragraph separator, a next-line, a
# vertical tab or a form feed reads as in the view ("- -").
_CHAIN_GAP_DASHED_ALL = re.compile(
    r"[ \t]{1,3}|[ \t]*-[ \t]*|[ \t]*(?:-[ \t]*)?\r?\n[ \t]*(?:-[ \t]*)?"
    r"|[ \t]*-[ \t]+-[ \t]*"
)
_DASH_SPACE_DASH = re.compile(r"-[ \t]+-")
# A Unicode decimal digit (category Nd, what ``\d`` matches in a str
# pattern): the only characters the rules or a view read as a digit (#569).
_ANY_DIGIT = re.compile(r"\d")
# How far the dashed readings go: none (as before #527), a dash next to a
# line break (#527), and also the #536 gaps (see :func:`_fixed_point`).
_DASHES_NONE, _DASHES_LINE, _DASHES_ALL = 0, 1, 2
# #536: the katakana long vowel mark written as a dash. Read as "-" in the
# dashed views only, and only between digits or between a digit and a line
# break ("4111<U+30FC>\n1111..."), so Japanese text is left as it is.
_LONG_VOWELS = frozenset((chr(0x30FC), chr(0xFF70)))  # and the halfwidth form
_LONG_VOWEL_AT = re.compile("[" + "".join(sorted(_LONG_VOWELS)) + "]")
_LONG_VOWEL_REACH = 3  # spaces or invisible characters looked past
# Line breaks of any kind (#536 review: a line separator after the mark).
_BREAKS = frozenset("\n\r\x0b\x0c\x85" + chr(0x2028) + chr(0x2029))
_CARD_GROUPS_MAX = 5  # 4-4-4-4-3, the most groups a card is written in


def _digit_chains(
    text: str,
    covered: list[tuple[int, int]],
    *,
    any_line: bool = False,
    dashes: int = _DASHES_ALL,
) -> list[list[tuple[int, int]]]:
    """Runs of digit groups joined by short gaps. A line break joins only
    after a group of four or eight, unless ``any_line`` (#504: see
    :func:`_card_retry_spans`). With ``dashes``, a line break with a dash
    next to it joins as well (#527)."""
    gaps = (_CHAIN_GAP, _CHAIN_GAP_DASHED, _CHAIN_GAP_DASHED_ALL)[dashes]
    chains: list[list[tuple[int, int]]] = []
    chain: list[tuple[int, int]] = []
    for g in _DIGIT_GROUP.finditer(text):
        start, end = g.span()
        i = bisect.bisect_left(covered, (start, end))
        if (i > 0 and covered[i - 1][1] > start) or (
            i < len(covered) and covered[i][0] < end
        ):
            if chain:
                chains.append(chain)
            chain = []  # taken by a rule: a break, like its marker
            continue
        gap = gaps.fullmatch(text, chain[-1][1], start) if chain else None
        if chain and (
            gap is None
            # A line break joins only after a group of four or eight, as in
            # a card split across lines (#120): a column of numbers isn't one
            # chain (#473 review: one card took a whole list with it).
            or (
                not any_line
                and "\n" in gap.group(0)
                and chain[-1][1] - chain[-1][0] not in (4, 8)
            )
        ):
            chains.append(chain)
            chain = []
        chain.append((start, end))
    if chain:
        chains.append(chain)
    return chains


def _has_card(text: str, chain: list[tuple[int, int]]) -> bool:
    """Some stretch of ``chain`` is card-shaped and Luhn-valid (#473)."""
    return next(_card_stretches(text, chain), None) is not None


def _card_stretches(
    text: str, chain: list[tuple[int, int]]
) -> Iterator[tuple[int, int]]:
    """The stretches of ``chain`` (first and last group index) that are
    card-shaped and Luhn-valid (#473)."""
    # #504: a group of two counts, except in a chain glued to letters at its
    # start ("De89 3704 0044 0532 0130 01", an IBAN that fails its check):
    # there a stretch ending in "01" passed Luhn by chance.
    start = chain[0][0]
    shortest = 3 if start > 0 and text[start - 1].isalpha() else 2
    for lo in range(len(chain)):
        first = text[chain[lo][0] : chain[lo][1]]
        if 13 <= len(first) <= 19 and luhn_valid(first):
            # One group, as before: a zero-padded card ("0004111...") is
            # still a card (leading zeros don't change Luhn).
            yield lo, lo
            continue
        if len(first) < 4 or first[0] == "0":
            # Every card grouping starts with a group of four or more, and no
            # card number starts with 0 (all zeros passes Luhn).
            continue
        digits = ""
        for hi in range(lo, min(lo + _CARD_GROUPS_MAX, len(chain))):
            group = text[chain[hi][0] : chain[hi][1]]
            if len(group) < shortest:
                # A group of one isn't a card grouping; one of two is (#504:
                # 4-4-4-2-2, 4-2-6-4, 4-4-2-4-2).
                break
            digits += group
            if len(digits) > 19:
                break
            if len(digits) >= 13 and luhn_valid(digits):
                yield lo, hi  # every stretch, not only the first that fits


# Group lengths of a card written one group per line: 4-6-5, 4-2-6-4,
# 5-5-5, 6-6-4, 4-4-4-3, 4-4-4-2-2, 8-8 (#504 review).
_LINE_CARD_GROUPS = frozenset((2, 3, 4, 5, 6, 8))


def _card_retry_spans(
    text: str, covered: list[tuple[int, int]], *, dashes: int = _DASHES_ALL
) -> list[tuple[int, int]]:
    """Whole digit chains that hold a card (#473): the neighbours go too, so
    no leftover digits form a new number on the recheck.

    #504 review: a card one group per line whose groups aren't all four or
    eight long ("qty 2 4111\n11\n111111\n1111", Amex "3782\n822463\n10005"
    after a number) split into chains that each held too few digits. The
    chains are also read with a line break joining after any group; a card
    stretch found there that spans more than one chain takes those chains
    whole, when it is one group per line, starts with a group of 4, 6 or 8,
    every group has a card group length, and the groups aren't all one
    length other than 4 or 8. A column of numbers is never
    taken for itself, only where some of its lines pass Luhn together as a
    card; a table with two numbers a row is not read across rows (#504
    review)."""
    spans = [
        (chain[0][0], chain[-1][1])
        for chain in _digit_chains(text, covered, dashes=dashes)
        if _has_card(text, chain)
    ]
    narrow = [
        (chain[0][0], chain[-1][1])
        for chain in _digit_chains(text, covered, dashes=dashes)
    ]
    starts = [s for s, _ in narrow]
    for chain in _digit_chains(text, covered, any_line=True, dashes=dashes):
        if not any("\n" in text[a[1] : b[0]] for a, b in itertools.pairwise(chain)):
            continue  # one line: the chains above already cover it
        for lo, hi in _card_stretches(text, chain):
            if chain[lo][1] - chain[lo][0] not in (4, 6, 8) or any(
                e - s not in _LINE_CARD_GROUPS for s, e in chain[lo : hi + 1]
            ):
                # A card grouping starts with 4, 6 or 8 digits; 7 or 9+ on a
                # line, or a column of 5-digit numbers (postal codes), isn't
                # one.
                continue
            if len({e - s for s, e in chain[lo : hi + 1]}) == 1 and (
                chain[lo][1] - chain[lo][0] not in (4, 8)
            ):
                continue  # 6-6-6: a column of ids, not a card grouping
            if any(
                "\n" not in text[a[1] : b[0]]
                for a, b in itertools.pairwise(chain[lo : hi + 1])
            ):
                continue  # two groups on a line: a table row, not a card
            first = bisect.bisect_right(starts, chain[lo][0]) - 1
            last = bisect.bisect_right(starts, chain[hi][0]) - 1
            if first != last:
                spans.append((narrow[first][0], narrow[last][1]))
    return spans


_RULES: list[tuple[str, re.Pattern[str], int, _Validator | None]] = [
    (
        "CARD",
        # Spaces or dashes between digits, or a line break (#120: a card
        # number split across lines); dots or slashes only between groups of
        # four ("4111.1111.1111.1111"), so dotted dates and times aren't
        # cards. The plain form ends at the last digit, whatever follows
        # ("...1111.", "...1111/12/27" with an expiry, "...1111.5"); only
        # the dotted form must not run on into more dotted digits.
        # Luhn-checked.
        re.compile(
            r"(?<![\d-])\d(?:(?:[ -]|[ \t]*\r?\n[ \t]*)?\d){12,18}(?![\d-])"
            r"|(?<![\d./-])\d{4}(?:([./])\d{4}){2}\1\d{4}(?![\d-]|[./]\d)"
        ),
        0,
        lambda m: 13 <= len(_digits(m)) <= 19 and _card_like(m),
    ),
    (
        # Dashes only: dots and spaces need an SSN word (below, #504):
        # "123 45 6789" or "version 123.45.6789" alone is too often
        # something else.
        "SSN",
        re.compile(r"(?<![\d-])(\d{3})-(\d{2})-(\d{4})(?![\d-])"),
        0,
        lambda m: _ssn_valid(m.group(1), m.group(2), m.group(3)),
    ),
    (
        # 9 digits after an SSN word, together or in 3-2-4 groups with the
        # same space, dot or dash between them (#504).
        "SSN",
        re.compile(
            r"(?i)\b(?:ssn|social security(?: number| no\.?)?)"
            + _KW_SEP
            + r"(\d{3}([ .-]?)\d{2}\2\d{4})\b"
        ),
        1,
        lambda m: _ssn_valid(*_ssn_parts(_digits(m, 1))),
    ),
    (
        "ACCOUNT",
        re.compile(
            r"(?i)\b(?:account|acct|a/c|routing|aba|sort code|iban"
            # #120: common non-English account words, in their "account
            # number" forms only: bare cuenta, compte, conta, conto,
            # rekening and счёт also mean a bill or a count.
            r"|n[úu]mero de cuenta|num[ée]ro de compte|kontonummer|konto"
            r"|n[úu]mero da conta|numero di conto|conto corrente|rekeningnummer"
            r"|номер сч[её]та)"
            r"(?:\s*(?:number|num|no\.?|#|nr\.?|n[º°]))?"
            + _KW_SEP
            + r"(\d[\d -]{2,22}\d)\b"
        ),
        1,
        lambda m: len(_digits(m, 1)) >= 4,
    ),
    (
        "OTP",
        re.compile(
            r"(?i)\b(?:otp|one[- ]time (?:password|passcode|code|pin)|verification code"
            r"|security code|confirmation code|login code|sign[- ]in code|2fa code"
            r"|auth(?:entication)? code|access code|your code(?: is)?|code is"
            # #120: common non-English code words. Bare código, codice and
            # код are not enough (postal codes, promo codes): a qualified
            # form, or "your code".
            r"|c[óo]digo de (?:verificaci[óo]n|seguridad|acceso|confirmaci[óo]n"
            r"|verifica[çc][ãa]o|seguran[çc]a)|(?:tu|su|seu) c[óo]digo"
            r"|code de (?:v[ée]rification|confirmation|s[ée]curit[ée]|connexion)"
            r"|best[äa]tigungscode|sicherheitscode|verifizierungscode|anmeldecode"
            r"|codice di (?:verifica|sicurezza|accesso)|tuo codice|kod weryfikacyjny"
            r"|verificatiecode|beveiligingscode|код подтверждения|ваш код)"
            # Up to 20 characters to the code; a marker counts as one, and the
            # code may start the next line (#504: "OTP 482913, <card>, <card>
            # or 551207" and "OTP 482913 or\n551207 or\n773311" left the
            # later codes once the first were markers). A line break only
            # right before the code or a marker: "code is below.\nOrder
            # 12345678" is an order number, but in "Your code:\n<card>\n551207"
            # the marker stands for codes taken on their own lines.
            r"(?:\[REDACTED:[A-Z_]+\]|\r?\n[ \t]*(?=\[REDACTED:)|[^\d\n]){0,20}?"
            r"(?:\r?\n[ \t]*)?"
            # #504: or one digit at a time, "4 8 2 9 1 3" (a space or a tab;
            # up to 16 digits).
            r"(\d{4,8}|\d(?:[ \t]\d){3,15})\b"
        ),
        1,
        None,
    ),
    (
        # CJK and Korean code words: no word boundary between CJK characters.
        "OTP",
        re.compile(
            r"(?:验证码|驗證碼|校验码|认证码|認証コード|確認コード|ワンタイムパスワード"
            r"|인증번호|인증 코드|인증코드)[^\d\n]{0,12}?(\d{4,8})(?!\d)"
        ),
        1,
        None,
    ),
    (
        # A code alone on its line (#120): how sign-in emails usually lay
        # codes out. Six to eight digits, or "123 456", right under a line
        # (or a line and a blank one) with a code word; a lone number under
        # an address or a total is left alone (postal codes, amounts).
        "OTP",
        re.compile(
            r"(?im)(?:\b(?:codes?|sign[- ]?in|log[- ]?in|enter|verif\w*|otp|pin"
            r"|passcode|confirm\w*|c[óo]digo|codice|код)\b"
            r"|コード|码|碼|번호"
            # #504: a card marker too. Three codes one per line can pass Luhn
            # together; the rest of the list must not hang on that.
            r"|\[REDACTED:CARD\])"
            # At most 300 characters from the code word to the line end:
            # unbounded, every code word on one very long line scanned to its
            # end (quadratic: 1.6 s for 160 KB of "PIN PIN ...", #155).
            r"[^\n]{0,300}\n(?:[ \t]*\r?\n)?[ \t]*(\d{3}[ -]\d{3}|\d{6,8})[ \t]*\r?$"
        ),
        1,
        None,
    ),
    (
        "OTP",
        re.compile(
            r"(?i)\b(\d{4,8})\b(?=[^\n]{0,15}\b(?:is|as) your\b[^\n]{0,25}"
            r"\b(?:code|otp|passcode|pin)\b)"
        ),
        1,
        None,
    ),
    (
        "PASSWORD",
        re.compile(
            r"(?i)\b(?:password|passwd|pwd|passcode|pin|passphrase"
            # #120: common non-English password words.
            r"|contrase[ñn]a|mot de passe|passwort|kennwort|senha|wachtwoord"
            r"|пароль)\b"
            # #155: filler between the keyword and the value ("PIN number
            # 1234", "password was changed to X", "password for the bank
            # is X"), then the value. An ordinary word right after the
            # keyword ("password reset", "PIN pad") is not a value.
            # "for the bank" (also "of", and "to the wifi", #279) counts only
            # when "is", "was", ":" or "=" follows, so "passphrase for the
            # vault." doesn't take "vault." as a value. After "to" the
            # article is required: in "password to hunter2 is wrong" the
            # word after "to" is the secret, not what it is for. Not after
            # "pin" ("pin to the board is fine" is a drawing pin).
            r"(?:\s+(?:for|of)\s+(?:the\s+|my\s+)?\w+\b(?=\s+(?:is|was)\b|\s*[:=])"
            r"|(?<!pin)\s+to\s+(?:the|my)\s+\w+\b(?=\s+(?:is|was)\b|\s*[:=]))?"
            r"[\"']?(?:\s+(?:number|no\.?|code|is|was|now|set to|changed to|to))*"
            # Possessive (*+): a long run of spaces after a keyword with no
            # value can't backtrack (it was quadratic, #155 review).
            r"\s*+[:=]?\s*+[\"']?([^\s\"',;]{3,})"
        ),
        1,
        lambda m: (
            not _is_marker(m.group(1))
            and m.group(1).lower().rstrip(".!?:") not in _NOT_A_SECRET
            and not _word_after_a_url(m)
            # #458: the keyword is a marker's own kind, "[REDACTED:PASSWORD]",
            # and only markers follow it. "]abc1" after it is still a value.
            and _ONLY_MARKERS.fullmatch(m.group(1)) is None
        ),
    ),
    (
        # #155: "pass", "pw", "key" and "combination" are ordinary words, so
        # the value must look like a secret (a digit or a symbol in it).
        "PASSWORD",
        re.compile(
            r"(?i)\b(?:pass|pw|pwd|key|combination|combo|security answer"
            r"|answer)\b(?:\s+(?:for\s+\w+(?:\s+\w+)?|is|was|now|changed to|set to"
            # No "[" in the value: "pass x[REDACTED:CARD]" keeps its kind.
            # Not starting with "@": "key@team.example" and "owner:pw@shop"
            # are an address and a host, not a value after a keyword.
            r"|to|=|:))*\s*+[:=]?\s*+[\"']?([^\s\"',;\[@][^\s\"',;\[]{3,})"
        ),
        1,
        lambda m: _secret_like(m.group(1)),
    ),
    (
        # #155: a credential pair, "user deploy / Tr0ub4dor&3", "login is
        # admin / X": the part after the slash, when it looks like a secret.
        "PASSWORD",
        re.compile(
            r"(?i)\b(?:login|creds?|credentials|user(?:name)?|sign[- ]?in)\b"
            r"[^\n/]{0,40}/\s*([^\s\"',;]{4,})"
        ),
        1,
        lambda m: _secret_like(m.group(1)),
    ),
    (
        # #155: "unlocks with X" ("opens with" is too common: "the app opens
        # with v2.1").
        "PASSWORD",
        re.compile(r"(?i)\bunlocks?\s+with\s+([^\s\"',;]{4,})"),
        1,
        lambda m: _secret_like(m.group(1)),
    ),
    (
        # #155: a quoted phrase called a password or passphrase, in either
        # order: "use 'correct horse battery staple' as the passphrase".
        "PASSWORD",
        re.compile(
            r"(?i)[\"']([^\"'\n]{6,64})[\"']\s+(?:as|is)\s+(?:the\s+|my\s+)?"
            r"(?:password|passphrase|passcode|pass\b)"
        ),
        1,
        None,
    ),
    (
        # #155: a security-question answer: "security answer for the bank
        # is Rexie", "maiden name answer is Fernandes".
        "PASSWORD",
        re.compile(
            # Only security or secret answers, and the value capitalised (a
            # name), so "the answer is yes" stays.
            r"(?i:\b(?:security (?:answer|question)|secret answer)\b)"
            r"[^\n.]{0,40}?(?i:\bis)\s+([A-Z][\w'-]{1,40})"
        ),
        1,
        None,
    ),
    (
        # #155: codes written in groups, near a code word in the same
        # sentence: "Your code: 552 913", "Enter 381-204 on the sign-in page",
        # "verification number 77 41 09", "disarm code: 4-4-1-9".
        "OTP",
        re.compile(
            r"(?i)\b(?:code|otp|pin|passcode|verification|verify|enter|type"
            r"|disarm|keypad)\b[^\n.\d]{0,25}?"
            # #504: one digit at a time with spaces or tabs, "4 8 2 9 1 3".
            r"(?<![\d-])(\d{3}[ -]\d{3}|\d{2} \d{2} \d{2}|\d(?:-\d){3,7}"
            r"|\d(?:[ \t]\d){3,15}|\d{4,8})"
            # Not the start of a longer grouped number: "code 555 123 4567"
            # is a phone number, not "555 123".
            # A tab too (#504 review: "code 4111<TAB>11<TAB>111111<TAB>1111").
            r"(?![\d-]|[ \t]\d)"
        ),
        1,
        lambda m: _grouped_code(m),
    ),
    (
        # #155: "use 908172 to approve", "type 7719 in the app": only with
        # what a code is for after it, so "Enter 2026 in the year field" and
        # "use 1000 to 2000 words" stay.
        "OTP",
        re.compile(
            r"(?i)\b(?:use|enter|type)\s+(\d{4,8})\s+(?:to\s+(?:approve|verify"
            r"|confirm|sign\s?in|log\s?in|unlock|continue|authori[sz]e|complete)"
            r"|(?:in|on|at)\s+the\s+(?:app|sign[- ]?in|log[- ]?in|login"
            r"|verification|keypad|prompt))\b"
        ),
        1,
        # The phrase after it already says it is a code, so a year-shaped
        # value counts too ("Use 1990 to unlock the door").
        None,
    ),
    (
        # #155: door, gate, garage, alarm, safe, voicemail, SIM and PUK codes.
        # A code word, "is" or ":" must come between ("the alarm 0700",
        # "Lock 2026 budget" stay).
        "OTP",
        re.compile(
            r"(?i)\b(?:door|gate|garage|alarm|safe|lock|voicemail|sim|puk"
            r"|building|entry|lockbox)\b"
            r"(?:\s+(?:code|pin|combination|number)(?:\s+for\s+the\s+\w+)?"
            r"(?:\s+is)?\s*+[:=]?|(?:\s+for\s+the\s+\w+)?(?:\s+is|\s*+[:=]))"
            r"\s*+(\d{4,8})(?!\d)"
        ),
        1,
        # A year only with a code word: "alarm code 1984" is a code, "the
        # alarm is 2026 model" isn't.
        lambda m: _not_year(m.group(1)) or _CODE_NOUN.search(m.group(0)) is not None,
    ),
    (
        # #155: card security codes ("CID" also names conferences and ids).
        "CVV",
        re.compile(r"(?i)\b(?:cvv2?|cvc2?|csc|card security code)\b\W{0,3}(\d{3,4})\b"),
        1,
        None,
    ),
    (
        # #155: checking/savings/BSB/full-number forms of an account number.
        "ACCOUNT",
        re.compile(
            r"(?i)\b(?:checking|savings|current account|bsb|full number(?: is)?"
            r"|account ending)\b\W{0,4}(\d[\d -]{2,22}\d)\b"
        ),
        1,
        lambda m: len(_digits(m, 1)) >= 4,
    ),
    (
        # #155: a long digit run in a sentence about banking or payment
        # ("Send the deposit to 3301 4422 9917 at First National", "Wire
        # details: ... number 9876543210"). A bare run with no such word
        # stays (order and tracking numbers, #120).
        "ACCOUNT",
        re.compile(
            r"(?i)\b(?:bank|wire|deposit|transfer|neft|imps|rtgs|ifsc|swift|ach"
            # #451: "debit" from Presidio's bank-account context words.
            r"|payee|beneficiary|debit)\b[^\n.]{0,60}?"
            r"(?<![\w+-])(\d(?:[ -]?\d){7,16})(?![\w-])"
        ),
        1,
        lambda m: _bank_run_is_account(m),
    ),
    (
        # #451: a US routing (ABA) number further on in a sentence about
        # routing ("the routing number for our bank is 021000021"), when it
        # passes the ABA checksum; right after the keyword it is already an
        # ACCOUNT. Shape, context words and checksum from Presidio's
        # aba_routing_recognizer.py (MIT; see THIRD_PARTY_LICENSES.md).
        "ACCOUNT",
        re.compile(
            r"(?i)\b(?:aba|routing|abarouting|bankrouting)\b[^\n.;]{0,60}?"
            r"(?<![\w-])([0123678]\d{3}-?\d{4}-?\d)(?![\w-])"
        ),
        1,
        lambda m: aba_valid(_digits(m, 1)),
    ),
    (
        # #155: government ids after their keyword: passport, driver's
        # licence, SSN/ITIN/EIN/TIN, Aadhaar, NI, Medicare, national id.
        "GOV_ID",
        re.compile(
            # Keywords in any case; the value itself upper case and digits
            # only, so it never runs on into the words after it.
            r"(?:(?i:\b(?:passport|driver'?s?\s+licen[cs]e|licen[cs]e\s+(?:no\.?|number)"
            # Not bare "id number", "DL", "PAN", "EIN" or "TIN": order ids,
            # flight numbers. EIN and TIN have their own rule, with the shape.
            r"|ssn|social(?:\s+security)?|itin|aadhaar|aadhar"
            r"|ni number|national insurance(?: number)?|nino|medicare"
            r"|national id(?:\s+number)?|national identity number)))\b"
            r"(?i:\s+(?:no\.?|number|num|#|card|is))*\s*+[:#]?\s*+"
            r"([A-Z0-9](?:[A-Z0-9]|[ -](?=[A-Z0-9])){5,20})"
        ),
        1,
        lambda m: (
            any(ch.isdigit() for ch in m.group(1)) and len(_alnum(m.group(1))) >= 6
        ),
    ),
    (
        # #155: "DL" and "PAN" in capitals, with a value of letters and
        # digits ("DL Y1234567", "PAN card ABCDE1234F"); "DL 1234567" is a
        # flight.
        "GOV_ID",
        re.compile(
            r"\b(?:DL|PAN)\b(?i:\s+(?:no\.?|number|num|#|card|is))*\s*+[:#]?\s*+"
            # Capitals and digits, or a PAN in any case (abcde1234f).
            r"((?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*\d)[A-Z0-9]{6,20}"
            r"|(?i:[a-z]{5}\d{4}[a-z]))\b"
        ),
        1,
        None,
    ),
    (
        # #155: US EIN and TIN, only in their official shapes (12-3456789,
        # or a TIN written like an SSN).
        "GOV_ID",
        re.compile(
            r"(?i:\b(?:ein|tin|employer identification number"
            r"|taxpayer identification number)\b)"
            r"(?i:\s+(?:no\.?|number|num|#|is))*\s*+[:#]?\s*+"
            r"(\d{2}-\d{7}|\d{3}-\d{2}-\d{4}|\d{9})(?![\d-])"
        ),
        1,
        None,
    ),
    (
        # #155: distinctive id shapes without a keyword: UK National
        # Insurance (QQ 12 34 56 C) and Indian PAN (ABCDE1234F).
        "GOV_ID",
        re.compile(
            r"\b[A-CEGHJ-PR-TW-Z]{2} ?\d{2} ?\d{2} ?\d{2} ?[A-D]\b"
            r"|\b[A-Z]{3}[ABCFGHLJPT][A-Z]\d{4}[A-Z]\b"
        ),
        0,
        None,
    ),
    (
        # CJK and Korean password words (no word boundary there).
        "PASSWORD",
        # \uff1a fullwidth colon, \uff0c fullwidth comma, \u3002 full stop.
        re.compile(
            r"(?:密码|密碼|パスワード|비밀번호)[\s:\uff1a=]{0,3}"
            r"([^\s\"',;\uff0c\u3002]{3,})"
        ),
        1,
        lambda m: not _is_marker(m.group(1)),
    ),
    (
        # A one-time recovery code (#16): five groups of four from the
        # 30-letter recovery alphabet (no 0, 1, I, L, O, U), any case.
        "RECOVERY_CODE",
        re.compile(
            r"(?i)(?<![A-Za-z0-9-])[A-HJKMNP-TV-Z2-9]{4}"
            r"(?:[ -]?[A-HJKMNP-TV-Z2-9]{4}){4}"
            r"(?![A-Za-z0-9-])"
        ),
        0,
        # Codes as shown (upper case, dashes) always match; otherwise one
        # digit is needed, so five ordinary four-letter words ("when next
        # week sara says") are not taken for a code.
        lambda m: (
            any(ch.isdigit() for ch in m.group(0))
            or (m.group(0).isupper() and "-" in m.group(0))
        ),
    ),
]

# #527: the CARD rule with a dash before or after a line break too
# ("4111-\n1111-\n..."), read only with ``dashes`` (see :func:`_fixed_point`).
_RULES_DASHED: list[tuple[str, re.Pattern[str], int, _Validator | None]] = [
    (
        "CARD",
        re.compile(
            r"(?<![\d-])\d(?:(?:[ -]|[ \t]*(?:-[ \t]*)?\r?\n[ \t]*(?:-[ \t]*)?)?\d)"
            r"{12,18}(?![\d-])"
            r"|(?<![\d./-])\d{4}(?:([./])\d{4}){2}\1\d{4}(?![\d-]|[./]\d)"
        ),
        _RULES[0][2],
        _RULES[0][3],
    ),
    *_RULES[1:],
]


# --- one-time tokens in URLs (#165) ------------------------------------------------
# A password-reset or magic sign-in link *is* the credential: whoever holds it
# can sign in. Emails carry them, so they are redacted before any model call,
# log or audit entry. Only the token is replaced; scheme, host and parameter
# names stay, so the link still says where it points (provenance).
_URL = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>\"'`]+")
_URL_TRAILING = ".,;:!?)]}'\""
# Query or fragment parameter names that carry a one-time secret.
_TOKEN_PARAM = re.compile(
    r"(?i)^(?:[a-z0-9_.-]*(?:token|secret|passwd|password|otp|nonce|signature)"
    r"|code|oobcode|auth|authcode|auth_code|key|apikey|api_key|access_key|sig"
    r"|ticket|session|sessionid|session_id|sid|hash|magic|login|reset|verify"
    r"|verification|confirm|confirmation|activation|activate|invite|t|k|h)$"
)
# A path segment that announces a one-time link; long segments after it are
# the token (``/reset-password/<token>``, ``/magic/<token>``).
_TOKEN_PATH = re.compile(
    r"(?i)(?:reset|magic|verif|confirm|activat|login|log-in|signin|sign-in"
    r"|sign_in|token|auth|invite|passwordless|one-?time|otp|unlock|recover)"
)
_TOKEN_SEGMENT = re.compile(r"^[A-Za-z0-9_\-.~=%+]{12,}$")
_PARAM = re.compile(r"([?&#;])([^=&#;]{1,64})=([^&#;]*)")
_MARKER_END = re.compile(r"\[REDACTED:[A-Z_]+\](?=[.,;:!?)\]}'\"]*$)")


def _token_len(segment: str) -> bool:
    return bool(_TOKEN_SEGMENT.match(segment)) and (
        any(c.isdigit() for c in segment) or len(segment) >= 20
    )


# Groups of four, a space, a no-break space, a dash or a spaced dash between
# them (#473 re-review: "DE89 - 3704", "DE89<U+00A0>3704"); any case (#155,
# #464: mixed case "De89..." is still an IBAN; validation upper-cases it).
_IBAN_SEP = r"(?:[ \u00a0]?-[ \u00a0]?|[ \u00a0])?"
_IBAN_CANDIDATE = re.compile(
    r"(?i)\b[A-Z]{2}\d{2}(?:" + _IBAN_SEP + r"[A-Z0-9]{4}){2,7}"
    r"(?:" + _IBAN_SEP + r"[A-Z0-9]{1,4})?\b"
)
_IBAN_SEP_CHARS = " -\u00a0"


def _iban_spans(text: str) -> list[tuple[int, int, str]]:
    """Spans of valid IBANs. For a country in the table the IBAN is cut at
    its length, so a group written after it ("BE68 5390 0754 7034 1500 EUR")
    isn't counted in and doesn't hide it (#451; Presidio retries shorter
    matches for the same reason). A cut inside a group isn't an IBAN.

    #464: a candidate that isn't an IBAN is retried from its next group, so
    a decoy in front ("XX12 DE89 3704 ...") doesn't hide the real one."""
    spans: list[tuple[int, int, str]] = []
    pos = 0
    while (m := _IBAN_CANDIDATE.search(text, pos)) is not None:
        found = _iban_end(text, m)
        if found is None:
            pos = m.start() + 1  # \b keeps the retry on a group boundary
            continue
        spans.append((m.start(), found, "IBAN"))
        pos = found
    return spans


def _iban_end(text: str, m: re.Match[str]) -> int | None:
    """Where the IBAN starting at the candidate ``m`` ends, or None."""
    end = m.end()
    length = iban_length(m.group(0)[:2])
    if length is not None:
        seen = 0
        for i, ch in enumerate(m.group(0)):
            if ch not in _IBAN_SEP_CHARS:
                seen += 1
                if seen == length:
                    end = m.start() + i + 1
                    break
        if seen < length or (end < len(text) and text[end].isalnum()):
            return None
    return end if iban_valid(text[m.start() : end]) else None


_GLUE = re.compile(r"[-_.~:+]")
_HEXISH = re.compile(r"[0-9a-f]{4,}")
_MAX_NEST = 3  # links inside links inside links, decoded this many times


def _strong_part(part: str) -> bool:
    """A part that is a token on its own: letters and digits mixed, or long
    and not a plain lower-case word."""
    if len(part) >= 10 and any(c.isdigit() for c in part):
        return any(c.isalpha() for c in part)
    return len(part) >= 20 and not (part.isalpha() and part.islower())


def _random_part(part: str) -> bool:
    """A part that reads as more of a token, not a word (``v2``, ``AbCd``)."""
    return (
        any(c.isdigit() or c.isupper() for c in part)
        or bool(_HEXISH.fullmatch(part))
        or _strong_part(part)
    )


def _token_run(run: str) -> bool:
    """Short random parts that together make a token: 12+ characters with
    at least three letters and three digits."""
    letters = sum(c.isalpha() for c in run)
    digits = sum(c.isdigit() for c in run)
    return len(run) >= 12 and letters >= 3 and digits >= 3


def _glued_token(segment: str) -> int | None:
    """Where a token glued to its keyword starts in one path segment
    (``magic-<token>``, ``reset_password_<token>``, ``magic<token>``, #178).

    The token is the run of random-looking parts at the end, back to a
    keyword or a plain word, if one part is a token on its own or the run
    as a whole is (``q8Zt-3vLx_Wm9kP2r-Ab``). A slug ending in a word
    (``login-tips-2024-edition``) or a date (``v2-2024-08-15``) stays whole."""
    bounds = []
    pos = 0
    for m in _GLUE.finditer(segment):
        bounds.append((pos, m.start()))
        pos = m.end()
    bounds.append((pos, len(segment)))
    bounds = [(a, b) for a, b in bounds if b > a]
    if not bounds:
        return None
    parts = [segment[a:b] for a, b in bounds]
    # The run of random-looking parts at the end (a base64url token may end
    # in a short part: ``-Rn4Wc8Ys1Hd_Jf``), back to a keyword or a word.
    i = len(parts)
    while i > 0 and not _TOKEN_PATH.search(parts[i - 1]) and _random_part(parts[i - 1]):
        i -= 1
    if (
        i < len(parts)
        and (
            any(_strong_part(p) for p in parts[i:])
            or _token_run(segment[bounds[i][0] :])
        )
        and _TOKEN_PATH.search(segment[: bounds[i][0]])
    ):
        # From the separator on, so "reset-password-" never ends right before
        # the marker: a second pass would read "-[REDACTED:...]" as the
        # password's value.
        return bounds[i][0] - 1
    # The keyword written straight onto the token: ``magic<token>``. The
    # keyword goes too: left against the marker, a word like "login" would
    # read as a credential label on a second pass.
    if i > 0:
        a, b = bounds[i - 1]
        keyword = _TOKEN_PATH.match(segment, a)
        if keyword is not None and _strong_part(segment[keyword.end() : b]):
            return a
    return None


def _nested_url_has_token(value: str, depth: int) -> bool:
    """Whether a percent-encoded link inside a query value or path segment
    carries a token (``continue=https%3A%2F%2F...%3Ftoken%3D...``, #178).
    Decoded up to three times (double encoding); a link that starts with
    ``//`` or ``/`` is read on a placeholder host."""
    current = value
    for _ in range(_MAX_NEST):
        if "%" not in current:
            return False
        decoded = unquote(current)
        if decoded == current:
            return False
        current = decoded
        probe = current.lstrip()
        if probe.startswith("//"):
            probe = "https:" + probe
        elif probe.startswith("/"):
            probe = "https://link.invalid" + probe
        if _url_token_spans(probe, depth=depth + 1):
            return True
    return False


def _url_token_spans(text: str, *, depth: int = 0) -> list[tuple[int, int, str]]:
    """Spans of one-time tokens inside URLs in ``text``."""
    spans: list[tuple[int, int, str]] = []
    for m in _URL.finditer(text):
        url = m.group(0)
        marker_end = _MARKER_END.search(url)
        if marker_end is not None:
            url = url[: marker_end.end()]  # keep a closing marker bracket
        else:
            url = url.rstrip(_URL_TRAILING)
        base = m.start()
        scheme_end = url.find("//")
        path_start = url.find("/", scheme_end + 2 if scheme_end >= 0 else 0)
        cut = min(
            (i for i in (url.find("?"), url.find("#")) if i >= 0), default=len(url)
        )
        paths = []
        if 0 <= path_start < cut:
            paths.append((path_start + 1, cut))
        hash_at = url.find("#")
        if hash_at >= 0 and url[hash_at + 1 : hash_at + 2] == "/":
            # A single-page app's route in the fragment: #/reset/<token>.
            end = url.find("?", hash_at)
            paths.append((hash_at + 2, end if end >= 0 else len(url)))
        for start, stop in paths:
            seen_keyword = False
            pos = start
            for segment in url[start:stop].split("/"):
                if seen_keyword and _token_len(segment):
                    spans.append((base + pos, base + pos + len(segment), "URL_TOKEN"))
                elif depth < _MAX_NEST and _nested_url_has_token(segment, depth):
                    # A whole link encoded into one segment (a tracker's path).
                    spans.append((base + pos, base + pos + len(segment), "URL_TOKEN"))
                elif _TOKEN_PATH.search(_MARKER.sub("", segment)):
                    # A marker's own name ("URL_TOKEN") is not a keyword, so a
                    # second pass reads the segment as the first one did.
                    glued = None if _MARKER.search(segment) else _glued_token(segment)
                    if glued is not None:
                        spans.append(
                            (base + pos + glued, base + pos + len(segment), "URL_TOKEN")
                        )
                    seen_keyword = True
                pos += len(segment) + 1
        for p in _PARAM.finditer(url, cut):
            name, value = p.group(2), p.group(3)
            if _MARKER.fullmatch(value):
                continue  # exactly a marker: a second pass must find nothing
            if len(value) >= 4 and _TOKEN_PARAM.match(name.strip()):
                spans.append((base + p.start(3), base + p.end(3), "URL_TOKEN"))
            elif depth < _MAX_NEST and _nested_url_has_token(value, depth):
                # The whole encoded link goes: mapping the token's place back
                # through the encoding isn't worth the risk of missing it.
                spans.append((base + p.start(3), base + p.end(3), "URL_TOKEN"))
    return spans


_LINK_OPENER = re.compile(r"[<(\[\"']*|\]\(|\[([^\]\n]{0,80})\]\(")
_URL_PUNCT = frozenset("/?&=#")
_AFTER_MARKER = frozenset("/?&=#.,;:!)>]'\"[")


def _never(start: int, end: int) -> bool:
    return False


def _redacted_link_values(text: str) -> Callable[[int, int], bool]:
    """#458: whether a password rule's value is a link around a marker from
    an earlier pass.

    The executor reruns the filter on approved text, which is already
    redacted, and refuses on any finding (ADR 0022 D5). On the first pass a
    password rule's value that overlaps a stronger span is skipped:
    "Sign in: https://x.com/magic/<token>" reads "/x.com/magic/<token>" as a
    credential pair's password, but the URL token came first. On the second
    pass the token is a marker, and nothing blocked the rule. This skips
    those values on every pass: the value starts inside a link and is URL
    structure around one marker ("/x.com/magic/", "?code=", then the
    marker, then nothing, punctuation or more URL).

    A secret next to a marker is still redacted: "?pw=Hunter22![marker]"
    (no URL structure before the marker), and anything outside a link.
    Only password rules: a card or SSN rule never skips (#458 review).
    """
    if _MARKER.search(text) is None:
        return lambda start, end: False
    links = [(u.start(), u.end()) for u in _URL.finditer(text)]
    starts = [s for s, _ in links]

    def in_link(start: int, end: int) -> bool:
        i = bisect.bisect_right(starts, start) - 1
        inside = i >= 0 and links[i][0] <= start < links[i][1]
        # Or the link starts right after an opening bracket or quote
        # ("pw: <https://...>"), or a markdown link's text ("password
        # [here](https://...)", "[Reset password](https://...)") that has
        # nothing secret-like in it.
        j = i + 1
        opener = (
            _LINK_OPENER.fullmatch(text, start, links[j][0])
            if j < len(links) and links[j][0] < end
            else None
        )
        opened = opener is not None and not any(
            _secret_like(word) for word in (opener.group(1) or "").split()
        )
        if not (inside or opened):
            return False
        tag = _MARKER.search(text, start, end) or _MARKER.match(text, end)
        if tag is None:
            return False
        before = text[start : tag.start()]
        after = text[tag.end() : max(end, tag.end())]
        return (
            (before == "" or not _URL_PUNCT.isdisjoint(before))
            and (after == "" or after[0] in _AFTER_MARKER)
            and _plain_link_text(before)
            and _plain_link_text(after)
        )

    return in_link


# Between a link's punctuation: a scheme, host, path word or parameter name
# ("https", "app.example.com", "reset-password", "token"), a short number
# ("1", "2026"), or a marker's own text.
_LINK_SPLIT = re.compile(r"[/?&=#:;\[\]()<>\"'\s]+")
_PLAIN_LINK_PART = re.compile(r"[A-Za-z][A-Za-z.\-_~]*|\d{1,4}|")


def _plain_link_text(part: str) -> bool:
    """#468 review: the recheck skips only plain link structure. A part
    with a digit inside a word, a symbol or userinfo ("user:pw@") may be a
    secret the first pass missed, so the recheck still flags it (and the
    executor refuses)."""
    return all(
        _PLAIN_LINK_PART.fullmatch(seg.rstrip(".,!?"))
        for seg in _LINK_SPLIT.split(part)
    )


# --- #504: the rules also read a normalised view of the text -----------------------
# A card, SSN or code written with odd separators (a no-break space, a
# zero-width space, a soft hyphen, an en dash, thin spaces, "_", a run of
# spaces, one group per list item) slipped past rules written for ASCII
# spaces and dashes. Each round now runs the rules twice: on the text, as
# before, and on a view of it where:
# - invisible characters are gone: format characters (Cf: zero-width, bidi
#   controls, the soft hyphen), combining marks (Mn, Me: variation selectors
#   too), Hangul fillers and the braille blank;
# - any Unicode space, line or paragraph separator, vertical tab, form feed,
#   next-line and lone carriage return is " ";
# - any dash, minus sign, hyphenation point or middle dot is "-";
# - any decimal digit is 0-9;
# - another character is NFKC-normalised only when that gives one character
#   and no digit (full-width letters and punctuation become ASCII); "1/4" or a
#   circled digit stays as it is, so it never glues digits to a value;
# - a run of spaces and tabs is one space;
# - "_" next to a digit is a space;
# - a list bullet ("- ", "* ", a bullet character) at the start of a line,
#   before a digit, is gone, so one group per list item reads as a card split
#   across lines (#120).
# Each view character keeps the span of the original it came from, so spans
# found in the view map back to the text, and the round's spans are the union
# of both. The text pass keeps every catch the rules made before (a separator
# the view drops can also glue a value to its neighbour). The rounds run on
# the redacted text itself, so the recheck agrees by construction.
_DROP = frozenset("\u115f\u1160\u3164\uffa0\u2800\ufffc\ufffd\u0640")
_DASH = frozenset("\u2212\u2796\ufe63\uff0d\u2027\u00b7\u02d7\u2043\u30fb")
_AS_SPACE = frozenset("\x0b\x0c\r\x85\u0f0b")
_VIEW_EDIT = re.compile(
    r"(?P<bullet>^[ \t]*[-*+\u2022\u2023\u2043\u2219\u25aa\u25e6\u00b7][ \t]+(?=\d))"
    r"|(?P<spaces>[ \t]{2,}|\t)"
    r"|(?P<under>(?<=\d)_|_(?=\d))"
    r"|(?P<other>(?:[^\x00-\x7f]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]|\r(?!\n))+)",
    re.MULTILINE,
)


def _invisible(ch: str) -> bool:
    """Format characters, combining marks, control characters other than
    the line and space ones (#504 review: NUL, SOH, BS, DEL, C1), private
    use, unassigned and surrogate code points, U+FFFC, U+FFFD, the Arabic
    tatweel and the fillers."""
    kind = unicodedata.category(ch)
    return (
        kind in ("Cf", "Mn", "Me", "Co", "Cn", "Cs")
        or (kind == "Cc" and ch not in _LINE_CONTROLS)
        or ch in _DROP
    )


# Controls that stay or read as a space: tab, line feed, and _AS_SPACE.
_LINE_CONTROLS = frozenset("\t\n\x0b\x0c\r\x85")
# Characters that may be invisible: anything outside ASCII, and ASCII
# controls other than tab and line feed.
_MAYBE_INVISIBLE = re.compile(r"[^\x09\x0a\x20-\x7e]")


def _spacing_mark_by_digit(text: str, i: int) -> bool:
    """A spacing mark (Mc) right after or before a digit (#504 review:
    "4<U+0903>1<U+0903>..."). In a word it stays."""
    if unicodedata.category(text[i]) != "Mc":
        return False
    return (i > 0 and text[i - 1].isdigit()) or (
        i + 1 < len(text) and text[i + 1].isdigit()
    )


def _view_char(ch: str, invisible: str) -> str:
    """What one character of an ``other`` run reads as in the view ("" for
    none). An invisible character reads as ``invisible``."""
    if ch in _AS_SPACE:
        return " "
    if _invisible(ch):
        return invisible
    kind = unicodedata.category(ch)
    if kind in ("Zs", "Zl", "Zp"):
        return " "
    if kind == "Pd" or ch in _DASH:
        return "-"
    if kind == "Nd":
        return str(unicodedata.decimal(ch))
    folded = unicodedata.normalize("NFKC", ch)
    if len(folded) != 1 or folded.isdigit():
        return ch  # "1/4", a circled or superscript digit: not a digit here
    kind = unicodedata.category(folded)
    if kind == "Zs":
        return " "
    if kind == "Pd":
        return "-"
    return folded


def _long_vowel_dash(text: str, i: int) -> bool:
    """``text[i]`` is the katakana long vowel mark (or its halfwidth form)
    between digits, or between a digit and a line break (#536). A space or
    an invisible character next to it is looked past, a few at most (#536
    review: "4111<U+30FC><ZWSP>1111..." and a line separator after it)."""
    if text[i] not in _LONG_VOWELS:
        return False
    before = _neighbour(text, i, -1)
    after = _neighbour(text, i, 1)
    return (before.isdigit() and (after.isdigit() or after in _BREAKS)) or (
        before in _BREAKS and after.isdigit()
    )


def _neighbour(text: str, i: int, step: int) -> str:
    """The first character from ``text[i]`` in direction ``step`` that isn't
    a space or invisible, within ``_LONG_VOWEL_REACH`` ("" if none)."""
    j = i + step
    for _ in range(_LONG_VOWEL_REACH):
        if not 0 <= j < len(text):
            return ""
        ch = text[j]
        if ch not in _BREAKS and (ch in " \t" or _invisible(ch) or ch.isspace()):
            j += step
            continue
        return ch
    return ""


def _normalised(
    text: str, invisible: str = "", *, dashes: int = _DASHES_NONE
) -> tuple[str, list[int], list[int]] | None:
    """The view of ``text`` the rules also read (#504), with, for each view
    character, where its original starts and ends in ``text``. Invisible
    characters read as ``invisible``: gone ("") or a space. With ``dashes``,
    the katakana long vowel mark between digits reads as "-" (#536). None
    when the view is ``text`` itself."""
    if _VIEW_EDIT.search(text) is None:
        return None
    out: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    last = ""  # the view's last character, to fold spaces next to spaces

    def space(a: int, b: int) -> None:
        nonlocal last
        if last == " ":
            ends[-1] = b  # one space for the whole run
        else:
            out.append(" ")
            starts.append(a)
            ends.append(b)
            last = " "

    pos = 0
    for m in _VIEW_EDIT.finditer(text):
        a, b = m.span()
        if a > pos:
            out.append(text[pos:a])
            starts.extend(range(pos, a))
            ends.extend(range(pos + 1, a + 1))
            last = text[a - 1]
        if m.lastgroup in ("spaces", "under"):
            space(a, b)
        elif m.lastgroup == "other":
            for i in range(a, b):
                if _spacing_mark_by_digit(text, i):
                    c = invisible
                elif dashes >= _DASHES_ALL and _long_vowel_dash(text, i):
                    c = "-"
                else:
                    c = _view_char(text[i], invisible)
                if c == " ":
                    space(i, i + 1)
                elif c:
                    out.append(c)
                    starts.append(i)
                    ends.append(i + 1)
                    last = c
        # a bullet adds nothing to the view
        pos = b
    if pos < len(text):
        out.append(text[pos:])
        starts.extend(range(pos, len(text)))
        ends.extend(range(pos + 1, len(text) + 1))
    return "".join(out), starts, ends


# #473 re-review: the first pass reruns on its own output until a round finds
# nothing. A round runs only when the one before redacted something; each
# takes at least one more code from a chain ("otp 1111, 2222, 3333, ..." or
# one code per line under a code word). Model input and logs get only the
# first pass, so it never stops early. A crafted chain would cost one full
# round per code (quadratic), so after this many rounds the digit runs that
# follow a marker are swept up as codes (grouped codes too), and the chain
# ends. #504 review: only the chain's region, a digit run that starts within
# a short reach of a code marker or of a run swept before it (visible
# characters; spaces and line breaks don't count), with no blank line
# between; sweeping every digit run redacted a whole email that listed
# backup codes. Over-redaction only near a chain this long. The sweep
# repeats each round; should a crafted chain still go on, every digit run
# left is swept after a few more rounds, so the rounds stay bounded.
_ROUNDS_BEFORE_SWEEP = 8
_ROUNDS_BEFORE_FULL_SWEEP = 12
_SWEEP = re.compile(r"\[REDACTED:OTP\]|(\d+)")  # any script (#504)
_FULL_SWEEP = re.compile(r"\d+")
_SWEEP_REACH = 25
_SWEEP_SPAN = 400  # characters, spaces included
_BLANK_LINE = re.compile(r"\n[ \t\r]*\n")
_SPACE = re.compile(r"\s+")


def _swept(text: str, *, full: bool) -> list[tuple[int, int, str]]:
    """The digit runs in ``text`` chained to a code marker, or all of them
    (``full``; see above)."""
    if full:
        return [(m.start(), m.end(), "OTP") for m in _FULL_SWEEP.finditer(text)]
    spans: list[tuple[int, int, str]] = []
    last = -1  # end of the last code marker or swept run
    for m in _SWEEP.finditer(text):
        if m.group(1) is None:
            last = m.end()
            continue
        if last < 0 or m.start() - last > _SWEEP_SPAN:
            continue  # the span cap keeps the cost linear
        gap = text[last : m.start()]
        if len(_SPACE.sub("", gap)) <= _SWEEP_REACH and not _BLANK_LINE.search(gap):
            spans.append((m.start(), m.end(), "OTP"))
            last = m.end()
    return spans


def redact(text: str, *, recheck: bool = False) -> RedactionResult:
    """Return ``text`` with sensitive values replaced by markers.

    ``recheck=True`` is only for text that is already the output of this
    filter: the executor's check of an approved payload and the stability
    evals. It skips a password rule's value that is a link around a marker
    from that earlier pass (#458), so the recheck finds nothing new. Every
    first pass (proposals, model input, logs, outbound text) uses the
    default, so a marker typed into raw text never hides anything (#468
    review).

    #473 re-review: the first pass reruns the rules on its own output until
    nothing more is found, so the recheck agrees by construction. A marker
    can bring a value into a rule's reach: "OTP 482913 or 551207" leaves
    551207 after one round, and the marker's "OTP" takes it in the next.
    The recheck needs no skip of its own for that, so it never lets a code
    out. The rounds after the first skip what the recheck skips (#458): the
    first round already saw the raw text.

    #504: each round also reads a normalised view of the text (see
    :func:`_normalised`); findings and markers apply to ``text`` itself.
    """
    spans = _fixed_point(text, recheck=recheck)
    if not spans:
        return RedactionResult(text=text, findings=())
    out, _ = _rebuilt(text, spans)
    return RedactionResult(
        text=out,
        findings=tuple(Finding(kind=k, start=s, end=e) for s, e, k in sorted(spans)),
    )


def _fixed_point(text: str, *, recheck: bool) -> list[tuple[int, int, str]]:
    """The spans to redact in ``text``: the rules rerun on their own output
    until a round finds nothing (#473 re-review).

    #522: the card retry may also read through password spans ("pin 4111 -
    11 - 111111 - 1111": the first group alone as the PIN). That read
    changes what later rounds see, and alone it lost values the rounds
    without it took (#522 reviews). So the rounds run without it first;
    only when they found a password do they also run with it, from the
    text, and the union reruns to a fixed point. Every value the rounds
    without it take stays taken.

    #527: a card one group per line with a dash at each break ("4111-\\n
    1111-\\n...") is read with ``dashes``: a dash next to a line break joins
    groups as the line break does. That reading too changes what later
    rounds see (longer runs, other card stretches), so it is a stage of its
    own on top: only for text with a dash next to a line break (without
    one, both readings are the same, and so is the redacted text), from the
    text, and the union with everything above reruns to a fixed point.

    #536: a dash on both sides of a space ("4111 - - 1111", and so a dash
    on both sides of a lone carriage return or a line separator, which the
    view reads as a space) and the katakana long vowel mark between digits
    are read at ``_DASHES_ALL``: one more stage on top of the #527 one, in
    the same way, for text that has them (in the text or a view)."""
    if recheck:
        return _one_pass(text, recheck=True)
    spans = _rounds(
        text,
        _one_pass(text, recheck=False, passwords=False, dashes=_DASHES_NONE),
        passwords=False,
        dashes=_DASHES_NONE,
    )
    # #569: the stage only lets the card retry read through password spans,
    # and a card needs digits; with no decimal digit in the text (nor so in
    # any view, which makes digits only from them) it finds what the rounds
    # above found, at twice their cost ("PIN " * 40000).
    if any(k == "PASSWORD" for _, _, k in spans) and _ANY_DIGIT.search(text):
        more = _rounds(
            text,
            _one_pass(text, recheck=False, dashes=_DASHES_NONE),
            passwords=True,
            dashes=_DASHES_NONE,
        )
        spans = _rounds(text, _merged(spans, more), passwords=True, dashes=_DASHES_NONE)
    for level, has in ((_DASHES_LINE, _has_dash_break), (_DASHES_ALL, _has_dash_gap)):
        if not has(text):
            continue  # this reading has nothing to read
        more = _rounds(
            text,
            _one_pass(text, recheck=False, dashes=level),
            passwords=True,
            dashes=level,
        )
        spans = _rounds(text, _merged(spans, more), passwords=True, dashes=level)
    return spans


def _has_dash_break(text: str) -> bool:
    """A dash next to a line break in ``text`` or in a view the rules read
    (#527 review: an en dash or a minus sign reads as "-" there, an NBSP as
    a space, and a ZWSP is gone)."""
    if _DASH_BREAK.search(text):
        return True
    for invisible in ("", " "):
        view = _normalised(text, invisible=invisible)
        if view is not None and _DASH_BREAK.search(view[0]):
            return True
    return False


def _has_dash_gap(text: str) -> bool:
    """What only ``_DASHES_ALL`` reads (#536): a dash on both sides of a
    space, or the katakana long vowel mark between digits, in ``text``, or a
    dash next to a line break or on both sides of a space in a view read at
    that level."""
    if _DASH_SPACE_DASH.search(text):
        return True
    if any(_long_vowel_dash(text, m.start()) for m in _LONG_VOWEL_AT.finditer(text)):
        return True
    for invisible in ("", " "):
        view = _normalised(text, invisible=invisible, dashes=_DASHES_ALL)
        if view is not None and (
            _DASH_SPACE_DASH.search(view[0]) or _DASH_BREAK.search(view[0])
        ):
            return True
    return False


def _rounds(
    text: str, spans: list[tuple[int, int, str]], *, passwords: bool, dashes: int
) -> list[tuple[int, int, str]]:
    """``spans`` grown by rerunning the rules on the redacted text until a
    round finds nothing (see :func:`_fixed_point`)."""
    rounds = 0
    while spans:
        out, back = _rebuilt(text, spans)
        more = _one_pass(out, recheck=True, passwords=passwords, dashes=dashes)
        if not more:
            break  # a fixed point: the recheck finds nothing either
        rounds += 1
        if rounds >= _ROUNDS_BEFORE_SWEEP:
            more += _swept(out, full=rounds >= _ROUNDS_BEFORE_FULL_SWEEP)
        grown = _merged(spans, [(back(s, True), back(e, False), k) for s, e, k in more])
        if grown == spans:
            break  # nothing new to take (no loop on a value inside a marker)
        spans = grown
    return spans


def _rebuilt(
    text: str, spans: list[tuple[int, int, str]]
) -> tuple[str, Callable[[int, bool], int]]:
    """``text`` with each span replaced by its marker, and a map from a
    position in that output back to ``text``: inside a marker, to the start
    of what it replaced (``at_start``) or its end."""
    out: list[str] = []
    marks: list[tuple[int, int, int, int]] = []  # out start, out end, start, end
    pos = size = 0
    for start, end, kind in sorted(spans):
        out.append(text[pos:start])
        size += start - pos
        tag = marker(kind)
        out.append(tag)
        marks.append((size, size + len(tag), start, end))
        size += len(tag)
        pos = end
    out.append(text[pos:])
    starts = [m[0] for m in marks]

    def back(p: int, at_start: bool) -> int:
        i = bisect.bisect_right(starts, p if at_start else p - 1) - 1
        if i < 0:
            return p
        _, o_end, start, end = marks[i]
        if p < o_end or (not at_start and p == o_end):
            return start if at_start else end
        return end + (p - o_end)

    return "".join(out), back


def _merged(
    old: list[tuple[int, int, str]], new: list[tuple[int, int, str]]
) -> list[tuple[int, int, str]]:
    """``old`` and ``new`` spans. A new span that takes in an old one (a
    value around a marker) becomes one span of the old kind: the earlier
    round's rule was the stronger one ("...&code=" around a URL token is
    still a URL token)."""
    tagged = sorted(
        [(s, e, k, 0) for s, e, k in old] + [(s, e, k, 1) for s, e, k in new]
    )
    out: list[tuple[int, int, str, int]] = []
    for s, e, k, rank in tagged:
        if out and s < out[-1][1]:
            ps, pe, pk, prank = out[-1]
            kind, best = (pk, prank) if prank <= rank else (k, rank)
            out[-1] = (ps, max(pe, e), kind, best)
        else:
            out.append((s, e, k, rank))
    return [(s, e, k) for s, e, k, _ in out]


def _one_pass(
    text: str, *, recheck: bool, passwords: bool = True, dashes: int = _DASHES_ALL
) -> list[tuple[int, int, str]]:
    """One round: every rule over ``text`` and over its normalised view
    (#504), the union of what they find, in ``text``. With an invisible
    character in the text, the view is read twice: once without it (a value
    split by it: "4111<ZWSP>1111...") and once with a space for it (a value
    glued by it to a neighbour: "2<ZWSP>4111<NBSP>1111...", #504 review)."""

    def rules(s: str) -> list[tuple[int, int, str]]:
        return _rules_pass(s, recheck=recheck, passwords=passwords, dashes=dashes)

    spans = rules(text)
    views = [_normalised(text, dashes=dashes)]
    if views[0] is not None and any(
        _invisible(m.group(0)) or _spacing_mark_by_digit(text, m.start())
        for m in _MAYBE_INVISIBLE.finditer(text)
    ):
        views.append(_normalised(text, invisible=" ", dashes=dashes))
    for view in views:
        if view is None:
            continue
        seen, starts, ends = view
        more = [(starts[s], ends[e - 1], k) for s, e, k in rules(seen)]
        if more:
            spans = _merged(spans, more)
    return spans


def _rules_pass(
    text: str, *, recheck: bool, passwords: bool = True, dashes: int = _DASHES_ALL
) -> list[tuple[int, int, str]]:
    """One round of every rule over ``text``: the spans to redact. With
    ``passwords``, the card retry also reads through password spans (#522);
    with ``dashes``, a dash next to a line break joins card groups (#527).
    See :func:`_fixed_point`."""
    # Work on (start, end, kind) spans in the original text, then rebuild once,
    # so positions in findings refer to the input. URL tokens first: a token
    # that also looks like a card or code is one secret with one marker.
    spans: list[tuple[int, int, str]] = _url_token_spans(text)
    # IBANs next, then the rules (#451: IBANs were the first rule).
    taken = sorted((s, e) for s, e, _ in spans)
    for start, end, kind in _iban_spans(text):
        i = bisect.bisect_left(taken, (start, end))
        if not (
            (i > 0 and taken[i - 1][1] > start)
            or (i < len(taken) and taken[i][0] < end)
        ):
            taken.insert(i, (start, end))
            spans.append((start, end, kind))
    # Kept spans never overlap, so sorted by start they are also sorted by
    # end: an overlap check needs only the neighbours (#155: a text with
    # thousands of findings stays linear-ish, not quadratic).
    covered = sorted((s, e) for s, e, _ in spans)
    in_link = _redacted_link_values(text) if recheck else _never
    for kind, pattern, group, validate in _RULES_DASHED if dashes else _RULES:
        for m in pattern.finditer(text):
            if validate is not None and not validate(m):
                continue
            start, end = m.span(group)
            if kind == "PASSWORD" and in_link(start, end):
                continue  # #458: the first pass skipped it as well
            i = bisect.bisect_left(covered, (start, end))
            if (i > 0 and covered[i - 1][1] > start) or (
                i < len(covered) and covered[i][0] < end
            ):
                continue  # already covered by an earlier (stronger) rule
            covered.insert(i, (start, end))
            spans.append((start, end, kind))
    for start, end in _card_retry_spans(text, covered, dashes=dashes):  # #473
        i = bisect.bisect_left(covered, (start, end))
        if (i > 0 and covered[i - 1][1] > start) or (
            i < len(covered) and covered[i][0] < end
        ):
            continue
        covered.insert(i, (start, end))
        spans.append((start, end, "CARD"))
    # #504 review: a code rule can take a group of a card ("code
    # 6011<TAB>1111\n<8 digits>": the line alone as a code), and the rest
    # stayed in plain text. Then the retry reads again, through spans taken
    # as codes, and a card it finds there replaces them. #522: then once more,
    # through spans taken as passwords too ("pin 4111 - 11 - 111111 - 1111":
    # the first group alone as the PIN). A pass of its own, after the codes'
    # pass, so it only adds: read through a password glued to letters
    # ("pwd Xy7 - 4111 - ..."), a chain starts at that password's digit and
    # takes no group of two, and the codes' pass alone would have found the
    # card (#522 review).
    spans = _read_through(text, spans, ("OTP",), dashes=dashes)
    if passwords:
        spans = _read_through(text, spans, ("OTP", "PASSWORD"), dashes=dashes)
    return spans


def _read_through(
    text: str,
    spans: list[tuple[int, int, str]],
    soft_kinds: tuple[str, ...],
    *,
    dashes: int,
) -> list[tuple[int, int, str]]:
    """``spans`` with the cards found by a card retry that reads through
    spans of ``soft_kinds`` (see :func:`_rules_pass`). A card replaces the
    soft spans it overlaps, grows to take them whole, and keeps the kind it
    replaced, in the order of ``soft_kinds``: a code's first, so the next
    round reads "OTP" in the marker and goes on to the codes after it ("code
    25833092\\n80645\\n542622 sent", #504 review)."""
    hard = sorted((s, e) for s, e, k in spans if k not in soft_kinds)
    soft = sorted((s, e, k) for s, e, k in spans if k in soft_kinds)
    codes = [(s, e) for s, e, _ in soft]
    code_starts = [s for s, _ in codes]
    dropped: set[tuple[int, int]] = set()
    added: list[tuple[int, int, str]] = []
    for start, end in _card_retry_spans(text, hard, dashes=dashes):
        i = bisect.bisect_left(hard, (start, end))
        if (i > 0 and hard[i - 1][1] > start) or (i < len(hard) and hard[i][0] < end):
            continue
        # The soft spans it overlaps (spans never overlap each other, so they
        # are neighbours in start order).
        j = max(bisect.bisect_left(code_starts, start) - 1, 0)
        took: set[str] = set()
        while j < len(codes) and codes[j][0] < end:
            if codes[j][1] > start:
                dropped.add(codes[j])
                took.add(soft[j][2])
                start, end = min(start, codes[j][0]), max(end, codes[j][1])
            j += 1
        hard.insert(bisect.bisect_left(hard, (start, end)), (start, end))
        added.append((start, end, next((k for k in soft_kinds if k in took), "CARD")))
    # Added apart: a card the same span as the one it replaces must not go
    # with it (#522: "pin -48412393-51144" lost its only marker).
    return [
        sp for sp in spans if sp[2] not in soft_kinds or (sp[0], sp[1]) not in dropped
    ] + added


def redact_text(text: str) -> str:
    """Shorthand for ``redact(text).text``."""
    return redact(text).text


def redact_obj(value: Any) -> Any:
    """Recursively redact strings in dicts/lists/tuples (e.g. audit details).

    :class:`Ref` values are typed ids, not free text: they pass unchanged.
    """
    if isinstance(value, Ref):
        return value
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {k: redact_obj(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact_obj(v) for v in value]
    return value
