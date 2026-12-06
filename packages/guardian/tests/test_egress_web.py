"""The ``web_fetch`` egress purpose (Phase 5 slice 3, ADR 0028): no static
hosts, only the hosts of the approval being run, GET only, no query string
or credentials, never a host another purpose uses. Every refusal has an
allowed control beside it."""

from __future__ import annotations

from collections.abc import Iterator

import httpx2
import pytest

from jarvis_guardian import egress
from jarvis_guardian.egress import Block, EgressBlockedError, Purpose


@pytest.fixture
def blocks() -> Iterator[list[Block]]:
    seen: list[Block] = []
    egress.set_block_handler(seen.append)
    yield seen
    egress.set_block_handler(None)


def _client() -> httpx2.Client:
    return egress.client(
        Purpose.WEB_FETCH,
        transport=httpx2.MockTransport(lambda r: httpx2.Response(200, text="ok")),
    )


def test_no_host_is_allowed_outside_an_approved_run(blocks: list[Block]) -> None:
    assert egress.ALLOWED_HOSTS[Purpose.WEB_FETCH] == ()
    assert not egress.host_allowed(Purpose.WEB_FETCH, "example.com")
    with _client() as c, pytest.raises(EgressBlockedError):
        c.get("https://example.com/page")
    assert blocks[-1].reason == "host_not_allowed"
    with egress.fetching_from(["example.com"]), _client() as c:  # control
        assert c.get("https://example.com/page").status_code == 200
    # The set ends with the block.
    assert not egress.host_allowed(Purpose.WEB_FETCH, "example.com")


def test_only_the_approved_hosts_and_never_a_reserved_one(blocks: list[Block]) -> None:
    with egress.fetching_from(["example.com", "api.anthropic.com"]):
        assert egress.host_allowed(Purpose.WEB_FETCH, "EXAMPLE.com.")
        assert not egress.host_allowed(Purpose.WEB_FETCH, "sub.example.com")
        assert not egress.host_allowed(Purpose.WEB_FETCH, "other.example")
        # Even if a payload named it: other purposes' hosts stay theirs.
        assert not egress.host_allowed(Purpose.WEB_FETCH, "api.anthropic.com")
        # And the set never widens another purpose.
        assert not egress.host_allowed(Purpose.MODEL, "example.com")


@pytest.mark.parametrize(
    ("method", "url", "reason"),
    [
        ("POST", "https://example.com/form", "path_not_allowed"),
        ("PUT", "https://example.com/page", "path_not_allowed"),
        ("GET", "https://example.com/page?id=secret", "path_not_allowed"),
        ("GET", "https://user:pw@example.com/page", "path_not_allowed"),
        ("GET", "https://example.com/" + "a" * 201, "path_not_allowed"),
        ("GET", "http://example.com/page", "scheme"),
        ("GET", "https://example.com:8443/page", "port"),
        ("GET", "https://example.com/a%2Fb", "path_not_allowed"),
    ],
)
def test_only_a_plain_get_of_the_page(
    method: str, url: str, reason: str, blocks: list[Block]
) -> None:
    with egress.fetching_from(["example.com"]), _client() as c:
        with pytest.raises(EgressBlockedError):
            c.request(method, url)
        assert blocks[-1].reason == reason
        assert c.get("https://example.com/page").status_code == 200  # control


def test_a_redirect_is_refused(blocks: list[Block]) -> None:
    moved = httpx2.MockTransport(
        lambda r: httpx2.Response(302, headers={"location": "https://evil.example/"})
    )
    with (
        egress.fetching_from(["example.com"]),
        egress.client(Purpose.WEB_FETCH, transport=moved) as c,
        pytest.raises(EgressBlockedError),
    ):
        c.get("https://example.com/page")
    assert blocks[-1].reason == "redirect"


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("https://Example.COM/Page", "https://example.com/Page"),
        ("https://example.com", "https://example.com/"),
        ("https://example.com:443/a/b-c_d.html", "https://example.com/a/b-c_d.html"),
        (
            "https://news.example.co.uk/2026/12/story",
            "https://news.example.co.uk/2026/12/story",
        ),
    ],
)
def test_web_url_accepts_and_canonicalises(raw: str, canonical: str) -> None:
    assert egress.web_url(raw) == (canonical, None)


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("http://example.com/", "scheme"),
        ("ftp://example.com/", "scheme"),
        ("https://example.com:8443/", "port"),
        ("https://user@example.com/", "userinfo"),
        ("https://a:b@example.com/", "userinfo"),
        ("https://example.com/p?q=1", "query"),
        ("https://example.com/p?", "query"),
        ("https://example.com/p#top", "fragment"),
        ("https://93.184.216.34/", "ip_literal"),
        ("https://[2001:db8::1]/", "ip_literal"),
        ("https://localhost/", "host_form"),
        ("https://example.123/", "host_form"),
        ("https://ex_ample.com/", "host_form"),
        ("https://xn--exmple-cua.com/", "idn_host"),
        ("https://api.anthropic.com/v1", "host_reserved"),
        ("https://gmail.googleapis.com/", "host_reserved"),
        ("https://web.push.apple.com/", "host_reserved"),
        ("https://example.com/a%2fb", "path_form"),
        ("https://example.com/a%2E%2E/b", "path_form"),
        ("https://example.com/a/../b", "path_form"),
        ("https://example.com/.env", "path_form"),
        ("https://example.com/a b", "url_form"),
        ("https://example.com/a\\b", "url_form"),
        ("https://exämple.com/", "url_form"),
        ("https://example.com/" + "a" * 200, "path_form"),
        ("https://example.com/" + "a" * 300, "url_form"),
        ("https://example.com/a<b>", "path_form"),
    ],
)
def test_web_url_refuses(raw: str, reason: str) -> None:
    assert egress.web_url(raw) == (None, reason)


@pytest.mark.parametrize(
    ("address", "allowed"),
    [
        ("64:ff9b::a9fe:a9fe", False),  # NAT64 of 169.254.169.254 (metadata)
        ("64:ff9b::c0a8:101", False),  # NAT64 of 192.168.1.1
        ("64:ff9b::808:808", True),  # NAT64 of 8.8.8.8 (public): control
        ("::a9fe:a9fe", False),  # IPv4-compatible 169.254.169.254
        ("::a00:1", False),  # IPv4-compatible 10.0.0.1
        ("::ffff:a9fe:a9fe", False),  # IPv4-mapped metadata (already refused)
        ("2606:4700::1111", True),  # a public IPv6 address: control
    ],
)
def test_embedded_ipv4_addresses_are_judged_by_the_ipv4_inside(
    address: str, allowed: bool
) -> None:
    assert egress.address_allowed(address) is allowed
