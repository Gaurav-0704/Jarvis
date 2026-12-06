"""The egress ``self`` purpose (#185): the self-audit's probe of the
operator's own server, one origin per run, and nothing else."""

from __future__ import annotations

import httpx2
import pytest

from jarvis_guardian import egress

SELF = egress.Purpose.SELF


def _problem(url: str, method: str = "GET") -> str | None:
    return egress.url_problem(SELF, httpx2.URL(url), method)


def test_outside_a_probe_run_nothing_is_allowed() -> None:
    assert _problem("http://127.0.0.1:8000/health") == "host_not_allowed"
    with egress.probing_self("http://127.0.0.1:8000"):  # control
        assert _problem("http://127.0.0.1:8000/health") is None


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8001/health",  # another port
        "https://127.0.0.1:8000/health",  # another scheme
        "http://10.0.0.5:8000/health",  # another host
        "http://api.anthropic.com:8000/health",  # a host another purpose uses
        "http://user:pw@127.0.0.1:8000/health",  # credentials in the URL
    ],
)
def test_only_the_probed_origin_exactly(url: str) -> None:
    with egress.probing_self("http://127.0.0.1:8000"):
        assert _problem(url) is not None, url
        assert _problem("http://127.0.0.1:8000/any/path", "POST") is None  # control


def test_default_ports_are_the_same_origin() -> None:
    with egress.probing_self("https://jarvis.tail1234.ts.net"):
        assert _problem("https://jarvis.tail1234.ts.net:443/health") is None
        assert _problem("https://jarvis.tail1234.ts.net:8443/health") is not None


def test_a_bad_probe_url_is_refused() -> None:
    with pytest.raises(ValueError), egress.probing_self("ftp://host"):
        pass


@pytest.mark.parametrize(
    ("address", "ok"),
    [
        ("127.0.0.1", True),  # the server may be this machine
        ("::1", True),
        ("10.0.0.5", True),  # or on the private network
        ("192.168.1.20", True),
        ("169.254.169.254", False),  # never a cloud metadata service
        ("::ffff:169.254.169.254", False),
        ("fd00:ec2::254", False),
        ("100.100.100.200", False),  # Alibaba Cloud metadata
        ("fd20:ce::254", False),  # Google Cloud metadata (IPv6)
        ("169.254.10.10", False),  # any link-local address
        ("fe80::1", False),
        ("224.0.0.1", False),  # multicast
        ("0.0.0.0", False),  # unspecified  # noqa: S104 - an address under test
    ],
)
def test_self_addresses(address: str, ok: bool) -> None:
    assert egress.self_address_allowed(address) is ok


def test_other_purposes_still_refuse_private_addresses() -> None:
    """Control: the relaxed rule is the probe's alone."""
    assert not egress.address_allowed("127.0.0.1")
    assert not egress.address_allowed("10.0.0.5")


def test_the_client_reaches_the_origin_and_reads_redirects_unfollowed() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/moved":
            return httpx2.Response(302, headers={"location": "http://evil.example/"})
        return httpx2.Response(200, json={"status": "ok"})

    transport = httpx2.MockTransport(handler)
    with (
        egress.probing_self("http://127.0.0.1:8000"),
        egress.client(SELF, transport=transport) as http,
    ):
        assert http.get("http://127.0.0.1:8000/health").status_code == 200
        # A 3xx is the probe's answer (an open route that redirects must
        # still fail its check), never followed.
        assert http.get("http://127.0.0.1:8000/moved").status_code == 302
        with pytest.raises(egress.EgressBlockedError):
            http.get("http://127.0.0.1:9999/health")


def test_other_purposes_still_refuse_redirects() -> None:
    """Control: reading a 3xx as an answer is the probe's alone."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(302, headers={"location": "https://evil.example/"})

    transport = httpx2.MockTransport(handler)
    with (
        egress.client(egress.Purpose.MODEL, transport=transport) as http,
        pytest.raises(egress.EgressBlockedError),
    ):
        http.get("https://api.anthropic.com/v1/models")
