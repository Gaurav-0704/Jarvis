"""mail.parse checks the ids inside a fetched message (#187).

The client checks the ids it lists, not the ``id`` and ``threadId`` that come
back inside a fetched message; both are stored in String(32) columns.
"""

from __future__ import annotations

import pytest
from fake_google import gmail_message

from jarvis_core.google import mail
from jarvis_core.google.client import GoogleError


def test_a_well_formed_message_keeps_its_ids() -> None:
    parsed = mail.parse(gmail_message("18c2f0a1b2c3d4e5"))
    assert parsed.gmail_id == "18c2f0a1b2c3d4e5"
    assert parsed.thread_id == "f18c2f0a1b2c3d4e5"


def test_a_32_character_thread_id_is_kept_whole() -> None:
    message = gmail_message("18c2f0a1b2c3d4e5")
    message["threadId"] = "0123456789abcdef" * 2
    assert mail.parse(message).thread_id == "0123456789abcdef" * 2


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", ""),
        ("id", "a" * 33),  # longer than the column
        ("id", "18C2F0A1"),  # Gmail ids are lower-case hex
        ("id", "../18c2"),
        ("id", "18c2\n"),
        ("id", chr(0xFF11) + chr(0xFF18) + "c2"),  # fullwidth digits
        ("threadId", ""),
        ("threadId", "f" * 33),  # was cut to 32 and kept
        ("threadId", "thread-1"),
        ("threadId", 18),
    ],
)
def test_a_message_with_a_bad_id_is_refused(field: str, value: object) -> None:
    message = gmail_message("18c2f0a1b2c3d4e5")
    message[field] = value
    with pytest.raises(GoogleError):
        mail.parse(message)
