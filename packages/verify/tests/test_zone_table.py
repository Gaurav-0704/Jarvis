"""Zone abbreviations that are words (#105), four-digit offsets and bare
"1200Z" (#251), and the dateparser zone data they use (reuse survey #446)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from jarvis_verify import zone_data, zones

TODAY = date(2026, 12, 2)
NY = ZoneInfo("America/New_York")


def converted(text: str) -> list[tuple[time, str]]:
    return [
        (z.said, z.local.strftime("%Y-%m-%d %H:%M"))
        for z in zones.find(text, TODAY, NY)
    ]


def passes(claim: str, source: str) -> bool:
    return zones.check(claim, None, [source], TODAY, NY)


# --- #105: ET / CT / MT / PT are also words ---------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "3pm PT appointment",  # physical therapy
        "Booked 10am PT session with Dana",
        "3pm pt",  # lower case: not the zone
        "the 2pm CT scan",
        "4pm MT exam",
    ],
)
def test_a_word_like_abbreviation_before_another_word_is_not_converted(
    text: str,
) -> None:
    """Not converted, and the time is never plain: it fails closed (#470)."""
    assert converted(text) == []
    time_said = zones._ANY_TIME.search(text)
    assert time_said is not None
    assert not passes(f"Booked {time_said.group(0)}", text)


def test_a_pt_appointment_is_no_longer_misconverted_but_stays_unverifiable() -> None:
    """#105's wrong conversion is gone; the time is unverifiable rather than
    plain, since "PT" right after a time may still be the zone (#470)."""
    source = "Reminder: 3pm PT appointment on Friday"
    assert converted(source) == []
    assert not passes("PT at 3pm", source)


@pytest.mark.parametrize(
    ("text", "local"),
    [
        ("Call 3pm PT Monday", "18:00"),
        ("Meeting 3PM ET Thursday", "15:00"),
        ("3PM ET Dec 4", "2026-12-04 15:00"),
        ("Call 3pm CT next week", "16:00"),
    ],
)
def test_a_zone_before_a_date_word_is_converted(text: str, local: str) -> None:
    """#470 review: a weekday, month or date after the zone ends the clause."""
    [(_, got)] = converted(text)
    assert got.endswith(local)


def test_the_unconverted_pacific_time_no_longer_passes_as_owner_time() -> None:
    """The verified fail-open: 3pm PT is 6pm for a New York owner."""
    assert not passes("Call at 3pm Monday", "Call 3pm PT Monday")
    assert passes("Call at 6pm Monday", "Call 3pm PT Monday")


@pytest.mark.parametrize(
    "text", ["3pm pt tmrw", "call 3pm Pt re: knee", "3pm PT appointment"]
)
def test_a_time_right_before_et_ct_mt_pt_in_any_case_is_never_plain(text: str) -> None:
    assert converted(text) == []
    assert not passes("Call at 3pm", text)


@pytest.mark.parametrize(
    "text",
    [
        "Call at 3pm PT",
        "Call at 3pm PT, then lunch",
        "Call at 3pm PT on Friday",
        "Call at 3pm PT.\nAgenda follows",
        "Call at 3pm ET\nAgenda follows",  # a new line ends the clause
        "Call at 3pm (PT)",
    ],
)
def test_a_word_like_abbreviation_at_a_clause_end_is_still_a_zone(text: str) -> None:
    assert [t for t, _ in converted(text)] == [time(15)]


def test_longer_abbreviations_still_match_in_any_case() -> None:
    assert converted("call at 3pm pst") == [(time(15), "2026-12-02 18:00")]


# --- #251: four-digit offsets and bare HHMMZ --------------------------------


def test_a_spaced_range_is_not_an_offset_and_its_time_is_unverifiable() -> None:
    assert converted("meet 10:00 -1200") == []
    assert not passes("Meeting at 10:00", "meet 10:00 -1200")


def test_a_range_ending_in_a_zoned_time_takes_that_zone() -> None:
    assert converted("from 10:00 -1100 GMT") == [
        (time(10), "2026-12-02 05:00"),
        (time(11), "2026-12-02 06:00"),
    ]


@pytest.mark.parametrize(
    ("text", "local"),
    [
        ("at 15:00 -0500 on December 3", "2026-12-03 15:00"),  # 05:00 can't end a range
        ("at 15:00 +0000 on December 3", "2026-12-03 10:00"),
        ("at 09:00 +0530 on December 3", "2026-12-02 22:30"),
    ],
)
def test_a_real_four_digit_offset_after_a_clock_is_converted(
    text: str, local: str
) -> None:
    assert [loc for _, loc in converted(text)] == [local]


@pytest.mark.parametrize(
    "text",
    [
        "at 15:00 +1530",  # no place uses UTC+15:30
        "at 3pm +0000",  # not after an HH:MM clock
        "at 15:00 UTC+5:17",  # not a real offset
    ],
)
def test_an_offset_that_is_not_read_makes_the_time_unverifiable(text: str) -> None:
    assert converted(text) == []
    assert not passes("At 3pm", text)


@pytest.mark.parametrize(
    "text", ["Room 1200z", "the model 1500Z is back", "Part 0930Z"]
)
def test_a_bare_hhmmz_without_a_time_word_is_not_a_time(text: str) -> None:
    assert converted(text) == []


@pytest.mark.parametrize(
    "text", ["check-in at 0900Z on December 4", "departs 1500Z", "ETA: 0730Z"]
)
def test_a_bare_hhmmz_after_a_time_word_is_converted(text: str) -> None:
    assert len(converted(text)) == 1


# --- other zone abbreviations from the table make a time unverifiable -------


def test_a_time_with_an_unconverted_zone_abbreviation_is_unverifiable() -> None:
    assert converted("Call at 3pm MSK") == []
    assert not passes("Call at 3pm", "Call at 3pm MSK")


def test_a_word_from_the_table_in_lower_case_or_mid_clause_is_not_a_zone_hint() -> None:
    assert passes("Show at 3pm", "The 3pm CAT show in the hall")
    assert passes("Lunch at 1pm", "Lunch at 1pm eat well")


# --- the imported data ------------------------------------------------------


def test_the_offset_table_holds_real_offsets() -> None:
    offsets = zone_data.UTC_OFFSETS
    assert min(offsets) == -12 * 3600 and max(offsets) == 14 * 3600
    for odd in (5 * 3600 + 1800, 5 * 3600 + 2700, 8 * 3600 + 2700, -(3 * 3600 + 1800)):
        assert odd in offsets  # India, Nepal, Eucla, Newfoundland
    assert 5 * 3600 + 17 * 60 not in offsets


# Where our reading differs from dateparser's one arbitrary pick.
CONFLICTS = {"ist": "India (Asia/Kolkata); dateparser picks Israel (+02:00)"}
# US short forms dateparser doesn't list (it has ET and PT).
NOT_IN_TABLE = {"ct", "mt"}


@pytest.mark.parametrize("abbr", sorted(zones._ABBREVIATIONS))
def test_our_abbreviations_agree_with_dateparser(abbr: str) -> None:
    if abbr in NOT_IN_TABLE:
        assert abbr.upper() not in zone_data.ABBREVIATION_OFFSETS
        return
    if abbr in CONFLICTS:
        assert zone_data.ABBREVIATION_OFFSETS[abbr.upper()] != 19800
        return
    tz = ZoneInfo(zones._ABBREVIATIONS[abbr])
    ours = {
        int(
            (
                datetime(2026, month, 15, 12, tzinfo=tz).utcoffset() or timedelta()
            ).total_seconds()
        )
        for month in (1, 7)
    }
    assert zone_data.ABBREVIATION_OFFSETS[abbr.upper()] in ours


def test_the_data_file_keeps_its_attribution() -> None:
    doc = zone_data.__doc__ or ""
    assert "dateparser" in doc and "Scrapinghub" in doc and "BSD-3-Clause" in doc
    # Word for word as in dateparser v1.5.1's LICENSE (#470 review).
    assert "Neither the name of DateParser nor the names of its contributors" in doc
    assert "4cb76b614b0bb6637942a0ca7f54f0ecafda6231" in doc
