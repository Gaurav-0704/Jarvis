"""The ``federation`` egress purpose (Phase 10 slice 2, ADR 0034): only the
peer of the approval being run, only POST to the inbox, and a tailnet peer
only through the sidecar's proxy."""

from __future__ import annotations

from collections.abc import Iterator

import httpx2
import pytest

from jarvis_guardian import egress
from jarvis_guardian.egress import EgressBlockedError, Purpose

PEER = "alice-fed.tail9999.ts.net"
PUBLIC_PEER = "alice.example.org"


def _ok(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json={"result": {"status": "accepted"}})


@pytest.fixture(autouse=True)
def _no_proxy() -> Iterator[None]:
    egress.configure_federation_proxy(None)
    yield
    egress.configure_federation_proxy(None)


def _client() -> httpx2.Client:
    return egress.client(Purpose.FEDERATION, transport=httpx2.MockTransport(_ok))


def test_only_the_peer_of_the_run_and_only_post_to_the_inbox() -> None:
    url = f"https://{PEER}/federation/inbox"
    with _client() as c:
        with pytest.raises(EgressBlockedError, match="host_not_allowed"):
            c.post(url, content=b"x")  # outside sending_to: no host at all
        with egress.sending_to([PEER]):
            assert c.post(url, content=b"x").status_code == 200  # control
            for bad in (
                f"https://{PEER}/federation/inbox?x=1",
                f"https://{PEER}/auth/login/options",
                f"https://{PEER}/app/",
                f"https://u:p@{PEER}/federation/inbox",
                f"http://{PEER}/federation/inbox",
                f"https://{PEER}:8443/federation/inbox",
                "https://other-fed.tail9999.ts.net/federation/inbox",
            ):
                with pytest.raises(EgressBlockedError):
                    c.post(bad, content=b"x")
            with pytest.raises(EgressBlockedError, match="path_not_allowed"):
                c.get(url)  # POST only


def test_a_reserved_host_is_never_a_peer() -> None:
    with (
        egress.sending_to(["api.anthropic.com"]),
        _client() as c,
        pytest.raises(EgressBlockedError, match="host_not_allowed"),
    ):
        c.post("https://api.anthropic.com/federation/inbox", content=b"x")


def test_a_tailnet_peer_needs_the_sidecar_proxy() -> None:
    url = f"https://{PEER}/federation/inbox"
    with (
        egress.sending_to([PEER]),
        egress.client(Purpose.FEDERATION) as c,
        pytest.raises(EgressBlockedError, match="no_tailnet_route"),
    ):
        c.post(url, content=b"x")


def test_with_the_proxy_a_tailnet_peer_goes_through_it() -> None:
    """Routed to the proxy (a closed port here): a connection error, not a
    block. Without the exception it would be refused as a private address."""
    egress.configure_federation_proxy("http://172.30.47.250:9")
    with egress.sending_to([PEER]), egress.client(Purpose.FEDERATION, timeout=2) as c:
        with pytest.raises(httpx2.TransportError) as caught:
            c.post(f"https://{PEER}/federation/inbox", content=b"x")
        assert not isinstance(caught.value, EgressBlockedError)


def test_a_public_peer_keeps_the_public_address_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    egress.configure_federation_proxy("http://172.30.47.250:9")
    monkeypatch.setattr(egress, "resolve", lambda host, port: ["10.0.0.5"])
    with (
        egress.sending_to([PUBLIC_PEER]),
        egress.client(Purpose.FEDERATION) as c,
        pytest.raises(EgressBlockedError, match="private_address"),
    ):
        c.post(f"https://{PUBLIC_PEER}/federation/inbox", content=b"x")


@pytest.mark.parametrize(
    "url",
    [
        "https://172.30.47.2:1055",
        "http://proxy.local:1055",
        "http://8.8.8.8:1055",
        "http://172.30.47.2",
        "http://172.30.47.2:1055/path",
        "http://u:p@172.30.47.2:1055",
        "http://127.0.0.1:1055",  # loopback: private, but not a network
        "http://169.254.169.254:80",  # link-local: the metadata service
    ],
)
def test_the_proxy_must_be_a_private_ipv4_literal(url: str) -> None:
    with pytest.raises(ValueError, match="private IPv4"):
        egress.configure_federation_proxy(url)
    egress.configure_federation_proxy("http://172.30.47.2:1055")  # control


def test_there_is_no_async_federation_client() -> None:
    with pytest.raises(ValueError, match="sync"):
        egress.async_client(Purpose.FEDERATION)
