"""Egress allowlist (#69, ADR 0020): the checks every outbound client gets."""

from __future__ import annotations

import ipaddress
import uuid
from collections.abc import Iterator
from typing import Any

import anyio
import httpcore2
import httpx2
import pytest

from jarvis_guardian import egress
from jarvis_guardian.egress import Block, EgressBlockedError, Purpose

OWNER = uuid.UUID("11111111-2222-4333-8444-555555555555")


@pytest.fixture
def blocks() -> Iterator[list[Block]]:
    seen: list[Block] = []
    egress.set_block_handler(seen.append)
    yield seen
    egress.set_block_handler(None)


def _ok(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json={"ok": True})


def _mock_client(purpose: Purpose, handler: Any = _ok) -> httpx2.Client:
    return egress.client(purpose, transport=httpx2.MockTransport(handler))


@pytest.mark.parametrize(
    ("purpose", "host", "allowed"),
    [
        (Purpose.MODEL, "api.anthropic.com", True),
        (Purpose.MODEL, "API.Anthropic.com.", True),
        (Purpose.MODEL, "api.anthropic.com.evil.example", False),
        (Purpose.MODEL, "gmail.googleapis.com", False),  # another purpose's host
        (Purpose.GOOGLE, "gmail.googleapis.com", True),
        (Purpose.GOOGLE, "oauth2.googleapis.com", True),
        (Purpose.GOOGLE, "www.googleapis.com", False),
        (Purpose.GOOGLE, "accounts.google.com", False),  # browser only
        (Purpose.PUSH, "web.push.apple.com", True),
        (Purpose.PUSH, "push.apple.com", False),  # suffix needs a label
        (Purpose.PUSH, "xpush.apple.com", False),
        (Purpose.PUSH, "fcm.googleapis.com", True),
    ],
)
def test_host_allowlist(purpose: Purpose, host: str, allowed: bool) -> None:
    assert egress.host_allowed(purpose, host) is allowed


@pytest.mark.parametrize(
    ("address", "allowed"),
    [
        ("142.250.72.10", True),  # positive control
        ("2607:f8b0:4005:80a::200a", True),
        ("10.0.0.5", False),
        ("172.16.3.4", False),
        ("192.168.1.1", False),
        ("127.0.0.1", False),
        ("0.0.0.0", False),  # noqa: S104 - an address under test, not a bind
        ("169.254.169.254", False),  # metadata
        ("100.64.0.1", False),  # carrier-grade NAT
        ("224.0.0.1", False),
        ("::1", False),
        ("fe80::1%eth0", False),
        ("fd00:ec2::254", False),
        ("::ffff:10.0.0.1", False),  # IPv4-mapped private
        ("::ffff:169.254.169.254", False),
        ("64:ff9b::a9fe:a9fe", False),  # NAT64 of the metadata service
        # 6to4 (2002::/16) carries an IPv4 address in bits 16-48; a relay
        # sends the packet there, so none is allowed (#181).
        ("2002:a9fe:a9fe::1", False),  # metadata
        ("2002:a00:1::1", False),  # 10.0.0.1
        ("2002:808:808::1", False),  # even a public IPv4 inside
        # Other IPv6 forms that carry an IPv4 address (review of #181):
        ("::ffff:0:a9fe:a9fe", False),  # SIIT IPv4-translated metadata
        ("::ffff:0:a00:1", False),  # SIIT IPv4-translated 10.0.0.1
        ("2001:0:4136:e378:8000:63bf:5601:5601", False),  # Teredo, metadata
        ("64:ff9b:1::a9fe:a9fe", False),  # local-use NAT64 (RFC 8215)
        ("not-an-ip", False),
    ],
)
def test_address_checks(address: str, allowed: bool) -> None:
    assert egress.address_allowed(address) is allowed


def test_6to4_is_refused_whatever_the_stdlib_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Python releases have disagreed on whether 2002::/16 is global; the
    egress rule must not depend on which one runs (#181)."""
    monkeypatch.setattr(ipaddress.IPv6Address, "is_global", property(lambda _: True))
    assert egress.address_allowed("2607:f8b0:4005:80a::200a")  # control
    assert not egress.address_allowed("2002:a9fe:a9fe::1")
    assert not egress.address_allowed("2002:808:808::1")
    assert not egress.address_allowed("2001:0:4136:e378:8000:63bf:5601:5601")


def test_allowed_request_goes_through() -> None:
    """Positive control for every refusal below."""
    with _mock_client(Purpose.GOOGLE) as c:
        assert c.get("https://gmail.googleapis.com/gmail/v1/users/me/profile").json()


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("https://evil.example/collect?d=secret", "host_not_allowed"),
        ("http://gmail.googleapis.com/x", "scheme"),
        ("https://gmail.googleapis.com:8443/x", "port"),
        ("https://142.250.72.10/x", "ip_literal"),
        ("https://169.254.169.254/latest/meta-data/", "ip_literal"),
        ("https://[::1]/x", "ip_literal"),
    ],
)
def test_refused_urls_are_reported_without_path_or_query(
    blocks: list[Block], url: str, reason: str
) -> None:
    with (
        egress.acting_for(OWNER),
        _mock_client(Purpose.GOOGLE) as c,
        pytest.raises(EgressBlockedError) as err,
    ):
        c.get(url)
    assert blocks[-1].reason == reason
    assert blocks[-1].owner_id == OWNER
    assert blocks[-1].purpose is Purpose.GOOGLE
    assert "secret" not in str(err.value) and "/x" not in str(err.value)


def test_no_owner_outside_acting_for(blocks: list[Block]) -> None:
    with _mock_client(Purpose.MODEL) as c, pytest.raises(EgressBlockedError):
        c.get("https://evil.example/")
    assert blocks[-1].owner_id is None


@pytest.mark.parametrize(
    "target",
    [
        "https://evil.example/x",
        "https://gmail.googleapis.com/gmail/v1/users/me/history",
    ],
)
def test_redirects_are_refused_even_when_asked_to_follow(
    blocks: list[Block], target: str
) -> None:
    def redirect(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(302, headers={"location": target})

    with (
        _mock_client(Purpose.GOOGLE, redirect) as c,
        pytest.raises(EgressBlockedError),
    ):
        c.get(
            "https://gmail.googleapis.com/gmail/v1/users/me/profile",
            follow_redirects=True,
        )
    assert blocks[-1].reason == "redirect"


def test_a_failing_handler_never_hides_the_block() -> None:
    def broken(block: Block) -> None:
        raise RuntimeError("db down")

    egress.set_block_handler(broken)
    try:
        with _mock_client(Purpose.MODEL) as c, pytest.raises(EgressBlockedError):
            c.get("https://evil.example/")
    finally:
        egress.set_block_handler(None)


# --- connect time: resolution, rebinding, proxies -----------------------------------


@pytest.fixture
def connects(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record where the real network layer would connect (nothing is opened)."""
    seen: list[str] = []

    def fake_connect(self: Any, host: str, port: int, *a: Any, **k: Any) -> Any:
        seen.append(host)
        raise httpcore2.ConnectError("test: not connecting")

    monkeypatch.setattr(httpcore2.SyncBackend, "connect_tcp", fake_connect)
    return seen


def test_connects_to_the_checked_address(
    monkeypatch: pytest.MonkeyPatch, connects: list[str]
) -> None:
    monkeypatch.setattr(egress, "resolve", lambda host, port: ["142.250.72.10"])
    with egress.client(Purpose.GOOGLE) as c, pytest.raises(httpx2.ConnectError):
        c.get("https://gmail.googleapis.com/gmail/v1/users/me/profile")
    assert connects == ["142.250.72.10"]  # the address, not a fresh lookup


@pytest.mark.parametrize(
    "answers",
    [["10.0.0.5"], ["142.250.72.10", "127.0.0.1"], ["169.254.169.254"], []],
)
def test_dns_answers_with_private_addresses_are_refused(
    monkeypatch: pytest.MonkeyPatch,
    connects: list[str],
    blocks: list[Block],
    answers: list[str],
) -> None:
    monkeypatch.setattr(egress, "resolve", lambda host, port: answers)
    with egress.client(Purpose.GOOGLE) as c, pytest.raises(EgressBlockedError):
        c.get("https://gmail.googleapis.com/gmail/v1/users/me/profile")
    assert connects == []
    assert blocks[-1].reason in {"private_address", "no_address"}


def test_environment_proxies_are_ignored(
    monkeypatch: pytest.MonkeyPatch, connects: list[str]
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://10.9.9.9:3128")
    monkeypatch.setenv("ALL_PROXY", "http://10.9.9.9:3128")
    monkeypatch.setattr(egress, "resolve", lambda host, port: ["142.250.72.10"])
    with egress.client(Purpose.GOOGLE) as c, pytest.raises(httpx2.ConnectError):
        c.get("https://gmail.googleapis.com/gmail/v1/users/me/profile")
    assert connects == ["142.250.72.10"]


def test_async_client_has_the_same_checks(
    monkeypatch: pytest.MonkeyPatch, blocks: list[Block]
) -> None:
    seen: list[str] = []

    async def fake_connect(self: Any, host: str, port: int, *a: Any, **k: Any) -> Any:
        seen.append(host)
        raise httpcore2.ConnectError("test: not connecting")

    monkeypatch.setattr(httpcore2.AnyIOBackend, "connect_tcp", fake_connect)

    async def run() -> None:
        async with egress.async_client(Purpose.MODEL) as c:
            with egress.acting_for(OWNER):
                with pytest.raises(EgressBlockedError):
                    await c.get("https://evil.example/")
                assert blocks[-1].owner_id == OWNER
                monkeypatch.setattr(egress, "resolve", lambda h, p: ["10.1.1.1"])
                with pytest.raises(EgressBlockedError):
                    await c.get("https://api.anthropic.com/v1/messages")
                assert blocks[-1].reason == "private_address"
                monkeypatch.setattr(egress, "resolve", lambda h, p: ["160.79.104.10"])
                with pytest.raises(httpx2.ConnectError):  # positive control
                    await c.get("https://api.anthropic.com/v1/messages")

    anyio.run(run)
    assert seen == ["160.79.104.10"]


def test_async_redirect_refused(blocks: list[Block]) -> None:
    def redirect(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(307, headers={"location": "https://evil.example/"})

    async def run() -> None:
        async with egress.async_client(
            Purpose.MODEL, transport=httpx2.MockTransport(redirect)
        ) as c:
            with pytest.raises(EgressBlockedError):
                await c.post("https://api.anthropic.com/v1/messages")

    anyio.run(run)
    assert blocks[-1].reason == "redirect"


# --- write paths (slice 4, ADR 0022 D6) ---------------------------------------------

CAL = "https://www.googleapis.com/calendar/v3/calendars/abc%40group.calendar.google.com"


@pytest.mark.parametrize(
    ("method", "url", "allowed"),
    [
        ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/drafts", True),
        ("GET", "https://gmail.googleapis.com/gmail/v1/users/me/drafts?q=x", True),
        ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/drafts/send", False),
        ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send", False),
        (
            "POST",
            "https://gmail.googleapis.com/upload/gmail/v1/users/me/messages/send",
            False,
        ),
        ("DELETE", "https://gmail.googleapis.com/gmail/v1/users/me/drafts", False),
        ("PUT", "https://gmail.googleapis.com/gmail/v1/users/me/drafts", False),
        (
            "POST",
            "https://gmail.googleapis.com/gmail/v1/users/me/settings/filters",
            False,
        ),
        ("POST", "https://www.googleapis.com/calendar/v3/calendars", True),
        (
            "POST",
            f"{CAL}/events?sendUpdates=none",
            True,
        ),
        ("POST", f"{CAL}/events?sendUpdates=all", False),
        ("POST", f"{CAL}/events", False),
        (
            "POST",
            "https://www.googleapis.com/calendar/v3/calendars/primary/events?sendUpdates=none",
            False,
        ),
        (
            "POST",
            "https://www.googleapis.com/calendar/v3/calendars/a%2e%2e%40group.calendar.google.com/events?sendUpdates=none",
            False,
        ),
        (
            "GET",
            f"{CAL}/events/a0b1c2d3e4",
            True,
        ),
        ("DELETE", "https://www.googleapis.com/calendar/v3/calendars/abc", False),
        (
            "POST",
            "https://www.googleapis.com/calendar/v3/calendars/abc/events/x/move",
            False,
        ),
        (
            "POST",
            "https://www.googleapis.com/calendar/v3/calendars/abc%2F..%2Fprimary/events",
            False,
        ),
        ("POST", "https://www.googleapis.com/calendar/v3/calendars/primary/acl", False),
        ("POST", "https://www.googleapis.com/drive/v3/files", False),
    ],
)
def test_write_purpose_allows_drafts_and_own_calendar_only(
    blocks: list[Block], method: str, url: str, allowed: bool
) -> None:
    with _mock_client(Purpose.GOOGLE_WRITE) as c:
        if allowed:
            assert c.request(method, url).status_code == 200  # positive control
        else:
            with pytest.raises(EgressBlockedError):
                c.request(method, url)
            assert blocks[-1].reason == "path_not_allowed"


def test_path_rules_are_per_purpose() -> None:
    """Control: purposes without path rules are checked by host only (push
    endpoints are random paths); Google read and write purposes both refuse
    the send paths."""
    assert egress.request_allowed(Purpose.PUSH, "POST", "fcm.googleapis.com", "/any/x")
    for purpose in (Purpose.GOOGLE, Purpose.GOOGLE_WRITE):
        assert not egress.request_allowed(
            purpose, "POST", "gmail.googleapis.com", "/gmail/v1/users/me/drafts/send"
        )


@pytest.mark.parametrize(
    ("method", "url", "allowed"),
    [
        ("GET", "https://gmail.googleapis.com/gmail/v1/users/me/profile", True),
        ("GET", "https://gmail.googleapis.com/gmail/v1/users/me/messages/ab12", True),
        ("GET", "https://gmail.googleapis.com/gmail/v1/users/me/history", True),
        ("POST", "https://oauth2.googleapis.com/token", True),
        ("POST", "https://oauth2.googleapis.com/revoke", True),
        ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send", False),
        ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/drafts/send", False),
        ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/drafts", False),
        ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages", False),
        (
            "DELETE",
            "https://gmail.googleapis.com/gmail/v1/users/me/messages/ab12",
            False,
        ),
        (
            "GET",
            "https://gmail.googleapis.com/gmail/v1/users/me/settings/filters",
            False,
        ),
    ],
)
def test_the_read_purpose_cannot_send_or_write(
    blocks: list[Block], method: str, url: str, allowed: bool
) -> None:
    """Review finding: a grant that also holds compose must not be able to
    send through the read client either."""
    with _mock_client(Purpose.GOOGLE) as c:
        if allowed:
            assert c.request(method, url).status_code == 200  # positive control
        else:
            with pytest.raises(EgressBlockedError):
                c.request(method, url)
            assert blocks[-1].reason == "path_not_allowed"
