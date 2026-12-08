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

Two-letter US forms (``ET``, ``CT``, ``MT``, ``PT``) are also words ("3pm
PT appointment" is physical therapy, #105): they count only in upper case
and at the end of a clause (a date word may follow). A time right before
one that doesn't count is unverifiable, never plain. A four-digit offset
counts only after an HH:MM clock, when it is a real UTC offset and can't
be the end of a range ("10:00 -1200", #251). A bare "1200Z" needs a
time word before it. Offsets must be real ones and other zone
abbreviations make a time unverifiable, both from dateparser's table
(``zone_data``, data only, BSD-3-Clause).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jarvis_verify.zone_data import ABBREVIATION_OFFSETS, UTC_OFFSETS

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
# Abbreviations that are also words: upper case only, and only at the end of
# a clause (#105). The rest match in any case.
_WORDLIKE = ("et", "ct", "mt", "pt")
# Not followed, on the same line, by another word bar a few connectors and
# date words: "3pm PT Monday", "3PM ET Dec 4" are zones (#470 review).
_CLAUSE_END = (
    r"(?![ \t]+(?!(?:on|at|to|for|and|or|until|till|today|tomorrow|tmrw|tonight"
    r"|is|was|please|sharp|this|next"
    r"|mon(?:day)?|tue(?:s|sday)?|wed(?:nesday)?|thu(?:r|rs|rsday)?|fri(?:day)?"
    r"|sat(?:urday)?|sun(?:day)?"
    r"|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?"
    r"|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b)"
    r"[a-z])"
)
_ABBR_LONG = "|".join(
    sorted((a for a in _ABBREVIATIONS if a not in _WORDLIKE), key=len, reverse=True)
)
_ABBR_SHORT = rf"(?-i:{'|'.join(a.upper() for a in _WORDLIKE)})\b{_CLAUSE_END}"
_ABBR = rf"(?:{_ABBR_LONG})\b|{_ABBR_SHORT}"
# Other zone abbreviations (dateparser's table): not converted, but a time
# next to one is unverifiable. Upper case and clause end, since many are
# words ("CAT", "EAT", "ART").
_OTHER_ABBR = "|".join(
    sorted(
        (
            a
            for a in ABBREVIATION_OFFSETS
            if a.isalpha()
            and a.isupper()
            and a.lower() not in _ABBREVIATIONS
            and a not in ("UTC", "GMT", "UT")
        ),
        key=len,
        reverse=True,
    )
)
# "London time", "Pacific time", "Eastern Standard Time", "Universal Time".
_NAMED: dict[str, str] = {
    "universal": "UTC",
    "coordinated universal": "UTC",
    "greenwich mean": "UTC",
    "eastern": "America/New_York",
    "eastern standard": "America/New_York",
    "eastern daylight": "America/New_York",
    "central": "America/Chicago",
    "central standard": "America/Chicago",
    "mountain": "America/Denver",
    "pacific": "America/Los_Angeles",
    "pacific standard": "America/Los_Angeles",
    "pacific daylight": "America/Los_Angeles",
    "new york": "America/New_York",
    "chicago": "America/Chicago",
    "denver": "America/Denver",
    "los angeles": "America/Los_Angeles",
    "london": "Europe/London",
    "uk": "Europe/London",
    "dublin": "Europe/Dublin",
    "paris": "Europe/Paris",
    "berlin": "Europe/Berlin",
    "madrid": "Europe/Madrid",
    "amsterdam": "Europe/Amsterdam",
    "india": "Asia/Kolkata",
    "mumbai": "Asia/Kolkata",
    "delhi": "Asia/Kolkata",
    "dubai": "Asia/Dubai",
    "singapore": "Asia/Singapore",
    "hong kong": "Asia/Hong_Kong",
    "tokyo": "Asia/Tokyo",
    "sydney": "Australia/Sydney",
    # So "Central European Time" is never read as US Central (#114 review).
    "central european": "Europe/Paris",
    "eastern european": "Europe/Athens",
    "western european": "Europe/Lisbon",
}
_NAMED_RE = "|".join(
    re.escape(k).replace(r"\ ", r"\s+") for k in sorted(_NAMED, key=len, reverse=True)
)
_MINUS = chr(0x2212)  # the Unicode minus sign
# An offset is never followed by am/pm, a colon or a dot: "9am UTC-10am UTC"
# is a range, not 9am at UTC-10.
_OFFSET = rf"[+\-{_MINUS}]\d{{1,2}}(?::?\d{{2}})?(?![\d:.]|\s*[ap]\.?m\b)"
# US zone words written without "time" after a clock ("3 PM Eastern", #114).
_BARE_NAMED = {
    "eastern": "America/New_York",
    "central": "America/Chicago",
    "mountain": "America/Denver",
    "pacific": "America/Los_Angeles",
}
_NOT_AFTER_BARE = (
    r"(?!(?:on|at|to|for|and|or|until|till|today|tomorrow|tonight|is|was"
    r"|please|sharp)\b)[a-z]"
)
# After a four-digit offset: no zone, time or range marker, or the four
# digits are a range's end time ("from 10:00 -1100 GMT", #251).
_NOT_A_TIME_AFTER = (
    rf"(?!\s*(?:utc|gmt|z\b|{_ABBR}|[ap]\.?m\b|[\-{chr(0x2013)}{chr(0x2014)}]"
    r"|to\b|till\b|until\b))"
)
_ZONE = (
    rf"(?:(?:utc|gmt)(?:\s*{_OFFSET})?(?![a-z])|z\b"
    # #114: dotted "U.T.C." / "G.M.T.", and a four-digit offset after a time
    # ("15:00 +0000"). #251: only right after an HH:MM clock and a space
    # ("10:00-12:00" and "10:00-1200" stay ranges), with no time after it.
    r"|(?:u\.t\.c|g\.m\.t)\.?(?![a-z])"
    rf"|(?<=\d[:h]\d\d\s)[+\-{_MINUS}](?:[01]\d|2[0-3])[0-5]\d(?![\d:.])"
    rf"{_NOT_A_TIME_AFTER}"
    rf"|(?:{_NAMED_RE})\s+time\b"
    rf"|[A-Z][a-z]+/[A-Za-z_]+(?:/[A-Za-z_]+)?|{_ABBR}"
    # A bare US zone word only when no other word follows it, bar a few
    # connectors: "3 PM Eastern on Dec 4", but not "10am in central
    # London", "3pm mountain view office" or "Central European Time".
    rf"|(?:{'|'.join(_BARE_NAMED)})\b(?!\s+{_NOT_AFTER_BARE}))"
)
# #114: an ISO 8601 timestamp with its zone: "2026-12-03T23:00:00Z",
# "2026-12-03 23:00+00:00", "2026-12-03T23:00:00.000+0000". Its date is
# its own. A minus offset counts only in real ISO form (a "T" or seconds):
# "2026-12-03 10:00-11:00 UTC" is a written range, so the ISO form doesn't
# match it and the plain clock path reads it (#256 review).
_ISO_OFFSET = r"(?:[01]\d|2[0-3]):?[0-5]\d(?![\d:])"
_ISO = (
    r"(?P<isod>\d{4}-\d{2}-\d{2})(?:(?P<isot>T)| )(?P<isoh>[01]\d|2[0-3])"
    r":(?P<isom>[0-5]\d)(?P<isos>:[0-5]\d(?:\.\d{1,6})?)?\s*"
    rf"(?P<isoz>z\b|\+{_ISO_OFFSET}"
    rf"|(?(isot)(?:[\-{_MINUS}]{_ISO_OFFSET})"
    rf"|(?(isos)(?:[\-{_MINUS}]{_ISO_OFFSET})|(?!))))"
)
_MERIDIEM = r"(?:a\.?m\.?|p\.?m\.?)"
# A clock time: "11pm", "11 p.m.", "9:30am", "11.30pm", "15:00", "23h00",
# "noon", "midnight". A four-digit "2300" only counts right before a zone.
_CLOCK = (
    rf"(?:(?P<h>\d{{1,2}})(?:[:.](?P<m>\d{{2}}))?\s*(?P<ap>{_MERIDIEM})(?![a-z])"
    rf"|(?P<h24>\d{{1,2}})[:h](?P<m24>\d{{2}})(?![\d:])|(?P<word>noon|midnight))"
)
_HHMM = r"(?P<h4>[01]\d|2[0-3])(?P<m4>[0-5]\d)"
_SEP = r"\s*(?:,\s*|\bin\s+|\(\s*)?"
_ZONED = re.compile(
    rf"(?<![\w:.-]){_ISO}"
    rf"|(?<![\w:.]){_CLOCK}{_SEP}(?P<zone>{_ZONE})(?:\s*\))?"
    # "0900 UTC", and "0900Z" with no space (#114).
    rf"|(?<![\w:.]){_HHMM}(?:\s+(?P<zone4>{_ZONE})|(?P<zone4z>z)\b)",
    re.IGNORECASE,
)
_ANY_TIME = re.compile(rf"(?<![\w:.]){_CLOCK}", re.IGNORECASE)
# The start of a range ending at a zoned time: "10-11pm UTC", "9am to 5pm ET".
_RANGE_START = re.compile(
    rf"(?<![\w:.])(?:{_CLOCK}|(?P<bare>\d{{1,2}}))\s*(?:-|{chr(0x2013)}|{chr(0x2014)}"
    r"|to|till|until)\s*$",
    re.IGNORECASE,
)
# A word that looks like a zone right after a time the parser didn't read:
# the time is unverifiable, so a claim can't rely on it.
_ZONE_HINT = re.compile(
    rf"[\s,(]*(?:in\s+)?(?:utc|gmt|z\b|(?:{_ABBR_LONG})\b"
    # ET/CT/MT/PT in any case and before any word: not converted unless they
    # end a clause, but a time right before one is never plain (fails closed,
    # #470 review). "3pm PT appointment" is unverifiable, not 3pm owner time.
    rf"|(?:{'|'.join(_WORDLIKE)})\b"
    rf"|(?-i:(?:{_OTHER_ABBR})\b){_CLAUSE_END}"
    # A four-digit offset not read as one (a possible range end, or not a
    # real offset): the time can't be trusted either way (#251).
    rf"|[+\-{_MINUS}]\d{{4}}(?![\d:.])"
    r"|(?-i:[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\s+[Tt]ime\b))",
    re.IGNORECASE,
)
# Words that make "1200Z" a time: "at 0900Z", "departs 1500Z" (#251).
_TIME_WORD_BEFORE = re.compile(
    r"\b(?:at|by|from|until|till|to|before|after|starts?|ends?|begins?|time"
    r"|eta|etd|departs?|arrives?|departure|arrival|check-in)\s*:?\s*$",
    re.IGNORECASE,
)
MAX_ZONED = 50  # zoned times read per source; past it the source is unverifiable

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
    t = " ".join(token.strip().replace(_MINUS, "-").split())
    low = t.lower()
    if low.endswith(" time"):
        name = _NAMED.get(low.removesuffix(" time"))
        return ZoneInfo(name) if name and name != "UTC" else (UTC if name else None)
    if low in _ABBREVIATIONS:
        return ZoneInfo(_ABBREVIATIONS[low])
    if low in _BARE_NAMED:
        return ZoneInfo(_BARE_NAMED[low])
    if low == "z" or low.replace(".", "") in ("utc", "gmt"):
        return UTC
    m = re.fullmatch(r"(?:utc|gmt)?\s*(?:([+-])(\d{1,2})(?::?(\d{2}))?)?", low)
    if m is not None:
        if not m.group(1):
            return UTC
        hours, minutes = int(m.group(2)), int(m.group(3) or 0)
        delta = timedelta(hours=hours, minutes=minutes)
        offset = -delta if m.group(1) == "-" else delta
        # Only offsets some place uses (dateparser's table): "UTC+5:17" isn't one.
        if int(offset.total_seconds()) not in UTC_OFFSETS:
            return None
        return timezone(offset)
    if "/" in t:
        try:
            return ZoneInfo(t)
        except (ZoneInfoNotFoundError, ValueError):
            return None
    return None


def _clock(m: re.Match[str]) -> time | None:
    groups = m.groupdict()
    if groups.get("word"):
        return time(12) if groups["word"].lower() == "noon" else time(0)
    if groups.get("isoh") is not None:
        return time(int(groups["isoh"]), int(groups["isom"]))
    if groups.get("h4") is not None:
        return time(int(groups["h4"]), int(groups["m4"]))
    if groups.get("h24") is not None:
        h, mi = int(groups["h24"]), int(groups["m24"])
        return time(h, mi) if h < 24 and mi < 60 else None
    if groups.get("h") is None:
        return None
    h, mi = int(groups["h"]), int(groups["m"] or 0)
    if not 1 <= h <= 12 or mi > 59:
        return None
    pm = groups["ap"].lower().startswith("p")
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


def _line_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """From two lines above to one line below the time: calendar invites put
    "Date:" and "Time:" on lines of their own."""
    lo = start
    for _ in range(3):
        lo = text.rfind("\n", 0, max(lo - 1, 0)) + 1 if lo > 0 else 0
    hi = text.find("\n", end)
    if hi >= 0:
        nxt = text.find("\n", hi + 1)
        hi = len(text) if nxt < 0 else nxt
    else:
        hi = len(text)
    return max(lo, start - _WINDOW), min(hi, end + _WINDOW)


def _nearby_date(text: str, start: int, end: int, today: date) -> date | None:
    """The date written closest to a time, on its line or the lines around
    it, if any. A date on the same line beats one on another line, and an
    explicit date beats a bare weekday."""
    lo, hi = _line_bounds(text, start, end)
    found: list[tuple[int, int, int, date]] = []
    for m in _DATE.finditer(text, lo, hi):
        d = _date(m, today)
        if d is not None:
            before = m.start() >= end
            between = text[end : m.start()] if before else text[m.end() : start]
            distance = len(between)
            other_line = int("\n" in between)
            found.append((other_line, 0 if not m.group("wd") else 1, distance, d))
    return min(found)[3] if found else None


def _zoned(
    text: str,
    start: int,
    end: int,
    said: time,
    zone: tzinfo,
    today: date,
    owner_zone: tzinfo,
) -> ZonedTime:
    day = _nearby_date(text, start, end, today)
    moment = datetime.combine(day or today, said, tzinfo=zone)
    return ZonedTime(start, end, said, day, moment.astimezone(owner_zone))


def _could_end_a_range(token: str | None, said: time) -> bool:
    """True for a minus four-digit offset that also reads as a later clock
    time: "10:00 -1200" may be 10:00 to 12:00. "15:00 -0500" can't be (05:00
    is earlier), so it stays an offset."""
    t = (token or "").strip().replace(_MINUS, "-")
    if not re.fullmatch(r"-\d{4}", t):
        return False
    return time(int(t[1:3]), int(t[3:5])) > said


def find(text: str, today: date, owner_zone: tzinfo) -> list[ZonedTime]:
    """Every time in ``text`` that names its zone, converted, in order. The
    start of a range ("10-11pm UTC") takes the range's zone. At most
    :data:`MAX_ZONED`."""
    out: list[ZonedTime] = []
    for m in _ZONED.finditer(text):
        said = _clock(m)
        zone = _zone(
            m.group("isoz")
            or m.group("zone")
            or m.group("zone4")
            or m.group("zone4z")
            or ""
        )
        if said is None or zone is None:
            continue
        if _could_end_a_range(m.group("zone"), said):
            continue  # "10:00 -1200": left unverifiable by _ZONE_HINT (#251)
        if m.group("zone4z") and not _TIME_WORD_BEFORE.search(
            text, max(0, m.start() - 20), m.start()
        ):
            continue  # "Room 1200z", "model 1500Z" (#251)
        if m.group("isod"):
            # An ISO timestamp carries its own date: never a nearby one.
            try:
                day = date.fromisoformat(m.group("isod"))
            except ValueError:
                continue
            moment = datetime.combine(day, said, tzinfo=zone)
            out.append(
                ZonedTime(m.start(), m.end(), said, day, moment.astimezone(owner_zone))
            )
            if len(out) >= MAX_ZONED:
                break
            continue
        r = _RANGE_START.search(text, max(0, m.start() - 24), m.start())
        if r is not None and r.end() == m.start():
            first = _clock(r)
            if first is None and r.group("bare") is not None:
                h = int(r.group("bare"))
                if 1 <= h <= 12:  # "10-11pm": the end's half of the day
                    pm = said.hour >= 12 and h <= (said.hour % 12 or 12)
                    first = time(h % 12 + (12 if pm else 0))
            if first is not None:
                out.append(
                    _zoned(text, r.start(), r.end(), first, zone, today, owner_zone)
                )
        out.append(_zoned(text, m.start(), m.end(), said, zone, today, owner_zone))
        if len(out) >= MAX_ZONED:
            break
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
        return f"{_fmt_time(local.time())} your time (date not given)"
    return f"{local:%A} {local:%B} {local.day}, {_fmt_time(local.time())} your time"


# A forged conversion marker in the text itself ("[= 11:00 PM your time]"):
# only code writes the real one, so the look-alike is shown in round brackets.
_MARKER = re.compile("[\\[" + chr(0xFF3B) + chr(0x3010) + "]\\s*=")


def neutralise_markers(text: str) -> str:
    """Make "[=" in source text read "(=", so only code's annotations look
    like conversions."""
    return _MARKER.sub("(=", text)


def annotate(text: str, today: date, owner_zone: tzinfo) -> str:
    """``text`` with any "[=" look-alike neutralised and each zoned time
    followed by its converted value, e.g. "11pm UTC [= Thursday December 3,
    6:00 PM your time]"."""
    text = neutralise_markers(text)
    parts: list[str] = []
    last = 0
    for z in find(text, today, owner_zone):
        if z.end <= last:
            continue
        parts.append(text[last : z.end])
        parts.append(f" [= {describe(z)}]")
        last = z.end
    parts.append(text[last:])
    return "".join(parts)


def _covering(zoned: list[ZonedTime], pos: int) -> ZonedTime | None:
    for z in zoned:  # few (<= MAX_ZONED) and in order
        if z.start <= pos < z.end:
            return z
        if z.start > pos:
            break
    return None


def _times(text: str, today: date, owner_zone: tzinfo) -> list[time]:
    """Times a claim states, in the owner's zone (a zoned time is converted;
    a bare time is already the owner's)."""
    zoned = find(text, today, owner_zone)
    out: list[time] = []
    for m in _ANY_TIME.finditer(text):
        hit = _covering(zoned, m.start())
        if hit is not None:
            out.append(hit.local.time())
        elif (t := _clock(m)) is not None:
            out.append(t)
    return out


@dataclass
class _Source:
    zoned: list[ZonedTime]
    plain: set[time]  # times given with no zone
    unsure: set[time]  # times next to a zone-like word the parser didn't read
    full: bool  # more zoned times than are read


def _read(text: str, today: date, owner_zone: tzinfo) -> _Source:
    zoned = find(text, today, owner_zone)
    said = {z.said for z in zoned}
    plain: set[time] = set()
    unsure: set[time] = set()
    for m in _ANY_TIME.finditer(text):
        if _covering(zoned, m.start()) is not None:
            continue
        t = _clock(m)
        if t is None:
            continue
        if _ZONE_HINT.match(text, m.end()):
            unsure.add(t)
        elif t not in said:  # "11pm UTC ... yes, 11pm!" is the same 11pm
            plain.add(t)
    return _Source(zoned, plain, unsure, len(zoned) >= MAX_ZONED)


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
    sources state without a zone (a bare repeat of a zoned time doesn't
    count); it can't be a time whose zone the parser couldn't read. A date
    the claim gives for a converted time must be its converted date, and a
    claim can't keep the unconverted date of a time that moved to another
    day."""
    read = [_read(s, today, owner_zone) for s in sources]
    zoned = [z for r in read for z in r.zoned]
    unsure = {t for r in read for t in r.unsure}
    times = _times(claim_text, today, owner_zone)
    if not zoned and not (unsure & set(times)):
        return True
    if any(r.full for r in read) and times:
        return False  # too many times to check: never judged a match
    plain = {t for r in read for t in r.plain}
    matched: list[ZonedTime] = []
    for t in times:
        hits = [z for z in zoned if z.local.time() == t]
        if not hits and (t not in plain or t in unsure):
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
