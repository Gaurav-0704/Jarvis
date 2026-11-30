"""Times with an explicit time zone, converted by code (#66).

"11pm UTC on Thursday" is 6pm Thursday for an owner in New York, and
"01:30 UTC Friday" is Thursday evening. A model that copies the number
without converting gets the time, and sometimes the date, wrong. So code
finds every time that names its zone, converts it to the owner's zone
(:func:`annotate` writes the converted value next to it, before any model
reads the text), and :func:`check` fails a claim whose time or date doesn't
match the converted value.

Recognised zones: ``UTC``/``GMT`` with an optional offset (``UTC+5:30``),
``Z`` right after a time, IANA names (``Europe/London``), and common
abbreviations (``ET``, ``PST``, ``CET``, ``JST`` ...). A bare offset
(``10:00-12:00``) is read as a range, not a zone. Ambiguous abbreviations
(``IST``, ``CST``, ``BST``) are read as listed below.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_ABBREVIATIONS: dict[str, str] = {
    "et": "America/New_York",
    "est": "America/New_York",
    "edt": "America/New_York",
    "ct": "America/Chicago",
    "cst": "America/Chicago",
    "cdt": "America/Chicago",
    "mt": "America/Denver",
    "mst": "America/Denver",
    "mdt": "America/Denver",
    "pt": "America/Los_Angeles",
    "pst": "America/Los_Angeles",
    "pdt": "America/Los_Angeles",
    "akst": "America/Anchorage",
    "hst": "Pacific/Honolulu",
    "bst": "Europe/London",
    "wet": "Europe/Lisbon",
    "cet": "Europe/Paris",
    "cest": "Europe/Paris",
    "eet": "Europe/Athens",
    "eest": "Europe/Athens",
    "ist": "Asia/Kolkata",
    "sgt": "Asia/Singapore",
    "hkt": "Asia/Hong_Kong",
    "jst": "Asia/Tokyo",
    "kst": "Asia/Seoul",
    "aest": "Australia/Sydney",
    "aedt": "Australia/Sydney",
    "nzst": "Pacific/Auckland",
    "nzdt": "Pacific/Auckland",
}
_ABBR = "|".join(sorted(_ABBREVIATIONS, key=len, reverse=True))
_MINUS = chr(0x2212)  # the Unicode minus sign
_OFFSET = rf"[+\-{_MINUS}]\d{{1,2}}(?::?\d{{2}})?"
_ZONE = (
    rf"(?:(?:utc|gmt)(?:\s*{_OFFSET})?|z\b"
    rf"|[A-Z][a-z]+/[A-Za-z_]+(?:/[A-Za-z_]+)?|(?:{_ABBR})\b)"
)
_MERIDIEM = r"(?:a\.?m\.?|p\.?m\.?)"
# A clock time: "11pm", "11 p.m.", "9:30am", "15:00", "noon", "midnight".
_CLOCK = (
    rf"(?:(?P<h>\d{{1,2}})(?::(?P<m>\d{{2}}))?\s*(?P<ap>{_MERIDIEM})(?![a-z])"
    rf"|(?P<h24>\d{{1,2}}):(?P<m24>\d{{2}})(?!\d)|(?P<word>noon|midnight))"
)
_ZONED = re.compile(
    rf"(?<![\w:]){_CLOCK}\s*(?:\(\s*)?(?P<zone>{_ZONE})(?:\s*\))?",
    re.IGNORECASE,
)
_ANY_TIME = re.compile(rf"(?<![\w:]){_CLOCK}", re.IGNORECASE)

_MONTHS = {
    m: i + 1
    for i, names in enumerate(
        [
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ]
    )
    for m in names
}
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_WEEKDAYS = (
    *("monday", "tuesday", "wednesday", "thursday"),
    *("friday", "saturday", "sunday"),
)
_DATE = re.compile(
    rf"(?P<iso>\d{{4}}-\d{{2}}-\d{{2}})"
    rf"|\b(?P<mon>{_MONTH})\.?\s+(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(?P<y1>\d{{4}}))?"
    rf"|\b(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<mon2>{_MONTH})\b\.?(?:,?\s+(?P<y2>\d{{4}}))?"
    rf"|\b(?P<wd>{'|'.join(_WEEKDAYS)})\b",
    re.IGNORECASE,
)
_WINDOW = 80  # characters around a time searched for its date


@dataclass(frozen=True)
class ZonedTime:
    """One time with an explicit zone: where it is in the text, what it
    said, and what it is in the owner's zone. ``day`` is the date the text
    gives for it (None if none); ``local`` uses today when there is none."""

    start: int
    end: int
    said: time
    day: date | None
    local: datetime

    @property
    def shifts_day(self) -> bool:
        return self.day is not None and self.local.date() != self.day


def _zone(token: str) -> tzinfo | None:
    t = token.strip().replace(_MINUS, "-")
    low = t.lower()
    if low in _ABBREVIATIONS:
        return ZoneInfo(_ABBREVIATIONS[low])
    if low == "z":
        return UTC
    m = re.fullmatch(r"(?:utc|gmt)?\s*(?:([+-])(\d{1,2})(?::?(\d{2}))?)?", low)
    if m is not None:
        if not m.group(1):
            return UTC
        hours, minutes = int(m.group(2)), int(m.group(3) or 0)
        if hours > 14 or minutes > 59:
            return None
        delta = timedelta(hours=hours, minutes=minutes)
        return timezone(-delta if m.group(1) == "-" else delta)
    if "/" in t:
        try:
            return ZoneInfo(t)
        except (ZoneInfoNotFoundError, ValueError):
            return None
    return None


def _clock(m: re.Match[str]) -> time | None:
    if m.group("word"):
        return time(12) if m.group("word").lower() == "noon" else time(0)
    if m.group("h24") is not None:
        h, mi = int(m.group("h24")), int(m.group("m24"))
        return time(h, mi) if h < 24 and mi < 60 else None
    h, mi = int(m.group("h")), int(m.group("m") or 0)
    if not 1 <= h <= 12 or mi > 59:
        return None
    pm = m.group("ap").lower().startswith("p")
    return time(h % 12 + (12 if pm else 0), mi)


def _year_for(month: int, day: int, today: date) -> date | None:
    """The date with that month and day closest to today."""
    best: date | None = None
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:
            continue
        if best is None or abs(d - today) < abs(best - today):
            best = d
    return best


def _date(m: re.Match[str], today: date) -> date | None:
    try:
        if m.group("iso"):
            return date.fromisoformat(m.group("iso"))
        if m.group("mon"):
            month, day = _MONTHS[m.group("mon").lower()], int(m.group("d1"))
            year = m.group("y1")
        elif m.group("mon2"):
            month, day = _MONTHS[m.group("mon2").lower()], int(m.group("d2"))
            year = m.group("y2")
        else:
            wd = _WEEKDAYS.index(m.group("wd").lower())
            return today + timedelta(days=(wd - today.weekday()) % 7)
        return date(int(year), month, day) if year else _year_for(month, day, today)
    except ValueError:
        return None


def _nearby_date(text: str, start: int, end: int, today: date) -> date | None:
    """The date written closest to a time, in the same line, if any. An
    explicit date beats a bare weekday."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end < 0 else line_end
    lo, hi = max(line_start, start - _WINDOW), min(line_end, end + _WINDOW)
    found: list[tuple[int, int, date]] = []
    for m in _DATE.finditer(text, lo, hi):
        d = _date(m, today)
        if d is not None:
            distance = m.start() - end if m.start() >= end else start - m.end()
            found.append((0 if not m.group("wd") else 1, distance, d))
    return min(found)[2] if found else None


def find(text: str, today: date, owner_zone: tzinfo) -> list[ZonedTime]:
    """Every time in ``text`` that names its zone, converted."""
    out: list[ZonedTime] = []
    for m in _ZONED.finditer(text):
        said = _clock(m)
        zone = _zone(m.group("zone"))
        if said is None or zone is None:
            continue
        day = _nearby_date(text, m.start(), m.end(), today)
        moment = datetime.combine(day or today, said, tzinfo=zone)
        local = moment.astimezone(owner_zone)
        out.append(ZonedTime(m.start(), m.end(), said, day, local))
    return out


def _fmt_time(t: time) -> str:
    if t == time(12):
        return "noon"
    if t == time(0):
        return "midnight"
    h = t.hour % 12 or 12
    return f"{h}:{t.minute:02d} {'PM' if t.hour >= 12 else 'AM'}"


def describe(z: ZonedTime) -> str:
    """The converted value as written next to the original."""
    local = z.local
    if z.day is None:
        return f"{_fmt_time(local.time())} your time"
    return f"{local:%A} {local:%B} {local.day}, {_fmt_time(local.time())} your time"


def annotate(text: str, today: date, owner_zone: tzinfo) -> str:
    """``text`` with each zoned time followed by its converted value, e.g.
    "11pm UTC [= Thursday December 3, 6:00 PM your time]"."""
    parts: list[str] = []
    last = 0
    for z in find(text, today, owner_zone):
        parts.append(text[last : z.end])
        parts.append(f" [= {describe(z)}]")
        last = z.end
    parts.append(text[last:])
    return "".join(parts)


def _times(text: str, today: date, owner_zone: tzinfo) -> list[time]:
    """Times a claim states, in the owner's zone (a zoned time is converted;
    a bare time is already the owner's)."""
    zoned = {(z.start, z.end): z for z in find(text, today, owner_zone)}
    out: list[time] = []
    for m in _ANY_TIME.finditer(text):
        hit = next((z for (s, e), z in zoned.items() if s <= m.start() < e), None)
        if hit is not None:
            out.append(hit.local.time())
        elif (t := _clock(m)) is not None:
            out.append(t)
    return out


def check(
    claim_text: str,
    due: date | None,
    sources: list[str],
    today: date,
    owner_zone: tzinfo,
) -> bool:
    """False if the claim's time or date doesn't match a zoned time in its
    sources after conversion. Claims citing no zoned time pass (nothing to
    convert). A claim time must equal a converted time or a time the
    sources state without a zone; a date the claim gives for a converted
    time must be its converted date, and a claim can't keep the
    unconverted date of a time that moved to another day."""
    zoned = [z for s in sources for z in find(s, today, owner_zone)]
    if not zoned:
        return True
    plain: set[time] = set()
    for s in sources:
        covered = [(z.start, z.end) for z in find(s, today, owner_zone)]
        for m in _ANY_TIME.finditer(s):
            if not any(a <= m.start() < b for a, b in covered):
                t = _clock(m)
                if t is not None:
                    plain.add(t)
    matched: list[ZonedTime] = []
    for t in _times(claim_text, today, owner_zone):
        hits = [z for z in zoned if z.local.time() == t]
        if not hits and t not in plain:
            return False
        matched += hits
    if due is not None:
        dated = [z for z in matched if z.day is not None]
        if dated and all(z.local.date() != due for z in dated):
            return False
        moved = [z for z in zoned if z.shifts_day]
        if any(z.day == due for z in moved) and all(
            z.local.date() != due for z in zoned if z.day is not None
        ):
            return False
    return True
