"""Data-loss filter v0 (CLAUDE.md rule 9).

Redacts sensitive values before any LLM call, log line, audit entry or
outbound message:

* ``CARD``: 13-19 digit card numbers (spaces/dashes allowed), Luhn-checked
* ``IBAN``: IBANs, mod-97 checked
* ``SSN``: US social security numbers (``123-45-6789``, or 9 digits after an
  SSN keyword), excluding invalid ranges
* ``ACCOUNT``: account / routing / sort-code numbers after a keyword
* ``OTP``: one-time codes near an OTP keyword (either order)
* ``PASSWORD``: values after ``password``/``passcode``/``PIN`` keywords
* ``URL_TOKEN``: one-time tokens in URLs (password-reset, magic sign-in,
  verification links): token-named query and fragment values, and long
  path segments after a reset/sign-in/verify segment. The host stays.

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
import re
from collections.abc import Callable, Mapping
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


def iban_valid(raw: str) -> bool:
    """ISO 13616 mod-97 check."""
    iban = raw.replace(" ", "").upper()
    if not 15 <= len(iban) <= 34:
        return False
    rearranged = iban[4:] + iban[:4]
    numeric = "".join(str(int(c, 36)) for c in rearranged)
    return int(numeric) % 97 == 1


def _ssn_valid(area: str, group: str, serial: str) -> bool:
    return (
        area not in {"000", "666"}
        and not area.startswith("9")
        and group != "00"
        and serial != "0000"
    )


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
# Code words after which a year-shaped value may still be a code.
_CODE_WORD = re.compile(r"(?i)(?:code|otp|pin|passcode)\b")
_CODE_NOUN = re.compile(r"(?i)\b(?:code|pin|combination)\b")
_CODE_NOUN_ANY = re.compile(r"(?i)\b(?:code|otp|pin|passcode|password)\b")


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
        or _is_marker(core)
        or core.lower() in _NOT_A_SECRET
        or _NOT_SECRET_SHAPE.fullmatch(core)
    ):
        return False
    return any(ch.isdigit() for ch in core) or any(not ch.isalnum() for ch in core)


_RULES: list[tuple[str, re.Pattern[str], int, _Validator | None]] = [
    (
        "IBAN",
        re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b"),
        0,
        lambda m: iban_valid(m.group(0)),
    ),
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
        lambda m: 13 <= len(_digits(m)) <= 19 and luhn_valid(_digits(m)),
    ),
    (
        "SSN",
        re.compile(r"(?<![\d-])(\d{3})-(\d{2})-(\d{4})(?![\d-])"),
        0,
        lambda m: _ssn_valid(m.group(1), m.group(2), m.group(3)),
    ),
    (
        "SSN",
        re.compile(
            r"(?i)\b(?:ssn|social security(?: number| no\.?)?)" + _KW_SEP + r"(\d{9})\b"
        ),
        1,
        lambda m: _ssn_valid(m.group(1)[:3], m.group(1)[3:5], m.group(1)[5:]),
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
            r"[^\d\n]{0,20}?(\d{4,8})\b"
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
            r"(?im)(?:\b(?:code|sign[- ]?in|log[- ]?in|enter|verif\w*|otp|pin"
            r"|passcode|confirm\w*|c[óo]digo|codice|код)\b"
            r"|コード|码|碼|번호)"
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
            r"(?<![\d-])(\d{3}[ -]\d{3}|\d{2} \d{2} \d{2}|\d(?:-\d){3,7}|\d{4,8})"
            # Not the start of a longer grouped number: "code 555 123 4567"
            # is a phone number, not "555 123".
            r"(?![\d-]|[ ]\d)"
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
            r"|payee|beneficiary)\b[^\n.]{0,60}?"
            r"(?<![\w+-])(\d(?:[ -]?\d){7,16})(?![\w-])"
        ),
        1,
        lambda m: _bank_run_is_account(m),
    ),
    (
        # #155: IBANs written in lower case (mod-97 still checked).
        "IBAN",
        re.compile(r"\b[a-z]{2}\d{2}(?: ?[a-z0-9]{4}){2,7}(?: ?[a-z0-9]{1,4})?\b"),
        0,
        lambda m: iban_valid(m.group(0)),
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
        return bounds[i][0]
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
                if (
                    seen_keyword
                    and _TOKEN_SEGMENT.match(segment)
                    and (any(c.isdigit() for c in segment) or len(segment) >= 20)
                ):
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


def redact(text: str) -> RedactionResult:
    """Return ``text`` with sensitive values replaced by markers."""
    findings: list[Finding] = []
    # Work on (start, end, kind) spans in the original text, then rebuild once,
    # so positions in findings refer to the input. URL tokens first: a token
    # that also looks like a card or code is one secret with one marker.
    spans: list[tuple[int, int, str]] = _url_token_spans(text)
    # Kept spans never overlap, so sorted by start they are also sorted by
    # end: an overlap check needs only the neighbours (#155: a text with
    # thousands of findings stays linear-ish, not quadratic).
    covered = sorted((s, e) for s, e, _ in spans)
    for kind, pattern, group, validate in _RULES:
        for m in pattern.finditer(text):
            if validate is not None and not validate(m):
                continue
            start, end = m.span(group)
            i = bisect.bisect_left(covered, (start, end))
            if (i > 0 and covered[i - 1][1] > start) or (
                i < len(covered) and covered[i][0] < end
            ):
                continue  # already covered by an earlier (stronger) rule
            covered.insert(i, (start, end))
            spans.append((start, end, kind))
    if not spans:
        return RedactionResult(text=text, findings=())
    spans.sort()
    out: list[str] = []
    pos = 0
    for start, end, kind in spans:
        out.append(text[pos:start])
        out.append(marker(kind))
        findings.append(Finding(kind=kind, start=start, end=end))
        pos = end
    out.append(text[pos:])
    return RedactionResult(text="".join(out), findings=tuple(findings))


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
