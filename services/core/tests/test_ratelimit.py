"""Rate limits on the public auth endpoints (#15)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from signing_client import SigningTestClient as TestClient
from starlette.requests import Request

from jarvis_core.app import create_app
from jarvis_core.auth.ratelimit import (
    CEREMONY,
    LIMITS,
    RECOVERY,
    UNKNOWN_CLIENT,
    Limit,
    RateLimiter,
    client_key,
    rate_limited,
)
from jarvis_core.settings import Environment, Settings


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _limiter(per_ip: int = 3, global_: int = 5, window: float = 60) -> RateLimiter:
    return RateLimiter({"b": Limit(per_ip, global_, window)}, clock=CLOCK)


CLOCK = Clock()


@pytest.fixture(autouse=True)
def _reset_clock() -> None:
    CLOCK.now = 1000.0


# --- the limiter --------------------------------------------------------------


def test_per_ip_limit_then_window_slides() -> None:
    rl = _limiter()
    assert [rl.check("b", "1.1.1.1") for _ in range(3)] == [None, None, None]
    wait = rl.check("b", "1.1.1.1")
    assert wait == 60
    assert rl.check("b", "2.2.2.2") is None  # another address is unaffected
    CLOCK.now += 59
    assert rl.check("b", "1.1.1.1") == 1
    CLOCK.now += 1.01
    assert rl.check("b", "1.1.1.1") is None


def test_global_limit_across_addresses() -> None:
    rl = _limiter(per_ip=3, global_=5)
    allowed = [rl.check("b", f"10.0.0.{i}") for i in range(5)]
    assert allowed == [None] * 5
    assert rl.check("b", "10.0.0.99") is not None


def test_refused_per_ip_hits_do_not_use_the_global_budget() -> None:
    """One flooding address can't lock everyone else out."""
    rl = _limiter(per_ip=3, global_=5)
    for _ in range(100):
        rl.check("b", "6.6.6.6")
    assert rl.check("b", "7.7.7.7") is None
    assert rl.check("b", "8.8.8.8") is None


def test_tracked_keys_are_bounded() -> None:
    rl = RateLimiter({"b": Limit(1, 10**6, 60)}, clock=CLOCK, max_keys=100)
    for i in range(1000):
        rl.check("b", f"k{i}")
    assert len(rl._per_key) == 100


def test_unknown_bucket_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown"):
        rate_limited("nope")


def test_recovery_is_stricter_than_ceremonies() -> None:
    rec, cer = LIMITS[RECOVERY], LIMITS[CEREMONY]
    assert rec.per_ip / rec.window_seconds < cer.per_ip / cer.window_seconds
    assert rec.global_ / rec.window_seconds < cer.global_ / cer.window_seconds


# --- which address counts ---------------------------------------------------------


def _request(env: Environment, headers: dict[str, str], peer: str) -> Request:
    settings = Settings(environment=env)
    app = SimpleNamespace(state=SimpleNamespace(settings=settings))
    scope = {
        "type": "http",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": (peer, 1234),
        "app": app,
    }
    return Request(scope)


@pytest.mark.parametrize("env", [Environment.STAGING, Environment.PRODUCTION])
def test_deployed_uses_railway_x_real_ip_only(env: Environment) -> None:
    req = _request(
        env, {"X-Real-IP": "203.0.113.7", "X-Forwarded-For": "1.2.3.4"}, "100.64.0.2"
    )
    assert client_key(req) == "203.0.113.7"
    # Without the header: one shared key, never the proxy's address or a pass.
    assert client_key(_request(env, {}, "100.64.0.2")) == UNKNOWN_CLIENT


@pytest.mark.parametrize(
    ("value", "key"),
    [
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:ffff::1", "2001:db8:1:2::/64"),  # same /64, same key
        ("::ffff:203.0.113.9", "203.0.113.9"),
        ("not-an-ip", UNKNOWN_CLIENT),
        ("203.0.113.7, 10.0.0.1", UNKNOWN_CLIENT),  # a list is not one address
    ],
)
def test_ipv6_clients_are_keyed_by_their_64(value: str, key: str) -> None:
    assert client_key(_request(Environment.STAGING, {"X-Real-IP": value}, "x")) == key


def test_rotating_ipv6_addresses_share_one_limit() -> None:
    """Positive control for the /64 key: the per-address limit holds for a
    host that rotates through its /64."""
    rl = RateLimiter({"b": Limit(3, 10**6, 60)}, clock=CLOCK)
    keys = [
        client_key(
            _request(Environment.STAGING, {"X-Real-IP": f"2001:db8::{i:x}"}, "x")
        )
        for i in range(10)
    ]
    assert [rl.check("b", k) for k in keys].count(None) == 3


def test_a_client_only_check_leaves_the_global_budget_alone() -> None:
    """#354: the pairing route applies the global cap itself, to lookups
    with no live invite; its per-caller check doesn't touch it."""
    rl = _limiter(per_ip=3, global_=2)
    five = [rl.check("b", f"10.0.0.{i}", use_global=False) for i in range(5)]
    assert five == [None] * 5  # past the global cap of 2
    # Each caller still has its own limit: 10.0.0.1 has used 1 of 3.
    assert [rl.check("b", "10.0.0.1", use_global=False) for _ in range(3)] == [
        None,
        None,
        60,
    ]
    # The global budget is untouched: two global checks still pass.
    assert [rl.over_global("b"), rl.over_global("b"), rl.over_global("b")] == [
        False,
        False,
        True,
    ]
    CLOCK.now += 61
    assert rl.over_global("b") is False  # the window slides


def test_a_few_addresses_cannot_exhaust_the_global_limits() -> None:
    """Fewer than 50 flooding addresses leave room for the owner."""
    for bucket in (CEREMONY, RECOVERY):
        rl = RateLimiter(clock=CLOCK)
        for i in range(49):
            for _ in range(LIMITS[bucket].per_ip * 3):
                rl.check(bucket, f"198.51.100.{i}")
        assert rl.check(bucket, "203.0.113.200") is None, bucket


def test_local_ignores_forwarding_headers() -> None:
    """Locally nothing sits in front of the core, so client-set headers are
    ignored (positive control for the deployed case above)."""
    req = _request(
        Environment.LOCAL,
        {"X-Real-IP": "203.0.113.7", "X-Forwarded-For": "1.2.3.4"},
        "127.0.0.1",
    )
    assert client_key(req) == "127.0.0.1"


# --- on the real routes -----------------------------------------------------------


def test_login_routes_answer_429_with_retry_after(
    app_settings: Settings, clean_accounts: None, capsys: pytest.CaptureFixture[str]
) -> None:
    app = create_app(app_settings)
    with TestClient(app) as c:
        codes = [
            c.post(
                "/auth/login/options", headers={"X-Real-IP": f"198.51.100.{i}"}
            ).status_code
            for i in range(LIMITS[CEREMONY].per_ip + 1)
        ]
        verify = c.post(
            "/auth/login/verify",
            json={
                "challenge_id": "00000000-0000-0000-0000-000000000000",
                "credential": {},
            },
        )
        boot = c.post(
            "/auth/register/options",
            json={"display_name": "x", "device_name": "y"},
        )
    app.state.engine.dispose()
    # Spoofed X-Real-IP values don't spread the load locally.
    assert codes == [200] * LIMITS[CEREMONY].per_ip + [429]
    assert verify.status_code == 429 and int(verify.headers["Retry-After"]) >= 1
    assert boot.status_code == 429
    logs = capsys.readouterr().out
    assert '"msg": "auth rate limited", "bucket": "ceremony"' in logs
    assert "198.51.100." not in logs and "testclient" not in logs  # no address


def test_recover_route_is_rate_limited(
    app_settings: Settings, clean_accounts: None
) -> None:
    app = create_app(app_settings)
    with TestClient(app) as c:
        codes = [
            c.post(
                "/auth/recover/options",
                json={"code": "AAAA-AAAA-AAAA-AAAA-AAAA", "device_name": "Phone"},
            ).status_code
            for _ in range(LIMITS[RECOVERY].per_ip + 1)
        ]
    app.state.engine.dispose()
    assert codes == [401] * LIMITS[RECOVERY].per_ip + [429]


def test_session_routes_are_not_rate_limited_by_this(
    app_settings: Settings, clean_accounts: None
) -> None:
    """Control: the limiter is on the public ceremonies only."""
    app = create_app(app_settings)
    with TestClient(app) as c:
        codes = {
            c.get("/health").status_code for _ in range(LIMITS[CEREMONY].per_ip + 5)
        }
    app.state.engine.dispose()
    assert codes == {200}


# --- the laptop behind its tailnet sidecar (#201) --------------------------


PROXY = "172.30.47.2"


def _proxied(headers: list[tuple[str, str]], peer: str) -> Request:
    settings = Settings(
        environment=Environment.LOCAL,
        client_ip_source="proxy",
        trusted_proxies=[PROXY],
    )
    app = SimpleNamespace(state=SimpleNamespace(settings=settings))
    scope = {
        "type": "http",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers],
        "client": (peer, 1234),
        "app": app,
    }
    return Request(scope)


def test_proxy_source_keys_each_tailnet_device_separately() -> None:
    phone = client_key(_proxied([("X-Forwarded-For", "100.101.1.7")], PROXY))
    laptop = client_key(_proxied([("X-Forwarded-For", "100.101.1.9")], PROXY))
    assert (phone, laptop) == ("100.101.1.7", "100.101.1.9")


def test_proxy_source_uses_only_the_entry_the_proxy_appended() -> None:
    # A client's own X-Forwarded-For is further left; the proxy's is last.
    forged = _proxied([("X-Forwarded-For", "203.0.113.1, 100.101.1.7")], PROXY)
    assert client_key(forged) == "100.101.1.7"
    two_headers = _proxied(
        [("X-Forwarded-For", "203.0.113.1"), ("X-Forwarded-For", "100.101.1.7")],
        PROXY,
    )
    assert client_key(two_headers) == "100.101.1.7"


def test_proxy_header_from_anyone_else_is_ignored() -> None:
    # Not the trusted proxy: the header is ignored, the socket peer is the key.
    other = _proxied([("X-Forwarded-For", "203.0.113.1")], "172.30.47.3")
    assert client_key(other) == "172.30.47.3"
    # Control: the same header from the proxy is believed.
    assert client_key(_proxied([("X-Forwarded-For", "203.0.113.1")], PROXY)) == (
        "203.0.113.1"
    )


def test_proxy_without_header_falls_back_to_the_peer() -> None:
    assert client_key(_proxied([], PROXY)) == PROXY
    junk = _proxied([("X-Forwarded-For", "not-an-address")], PROXY)
    assert client_key(junk) == UNKNOWN_CLIENT


def test_one_flooding_device_does_not_lock_out_another() -> None:
    limiter = RateLimiter()
    flooder = client_key(_proxied([("X-Forwarded-For", "100.101.1.66")], PROXY))
    owner = client_key(_proxied([("X-Forwarded-For", "100.101.1.7")], PROXY))
    bucket = RECOVERY
    while limiter.check(bucket, flooder) is None:
        pass
    assert limiter.check(bucket, flooder) is not None  # the flooder is limited
    assert limiter.check(bucket, owner) is None  # the owner still gets through


@pytest.mark.parametrize(
    "proxies", [[], ["0.0.0.0/0"], ["172.30.47.0/29"], ["::/0"], ["*"]]
)
def test_proxy_source_needs_exact_addresses(proxies: list[str]) -> None:
    settings = Settings(client_ip_source="proxy", trusted_proxies=proxies)
    with pytest.raises(RuntimeError, match="JARVIS_TRUSTED_PROXIES"):
        settings.validate_for_environment()
    # Control: an exact address is accepted.
    Settings(
        client_ip_source="proxy", trusted_proxies=[PROXY]
    ).validate_for_environment()


def test_proxy_source_keys_tailnet_ipv6_per_device() -> None:
    """Tailnet IPv6 addresses share one /64 (fd7a:115c:a1e0::/48): through the
    proxy each address is its own key, or every device would share one."""
    a = client_key(_proxied([("X-Forwarded-For", "fd7a:115c:a1e0::1a2b:3c4d")], PROXY))
    b = client_key(_proxied([("X-Forwarded-For", "fd7a:115c:a1e0::5e6f:7081")], PROXY))
    assert a != b
    assert a == "fd7a:115c:a1e0::1a2b:3c4d"
    # Control: a direct (not proxied) IPv6 peer is still keyed by its /64.
    direct = _request(Environment.LOCAL, {}, "2001:db8:1:2:3:4:5:6")
    assert client_key(direct) == "2001:db8:1:2::/64"


FED_NODE = "172.30.47.4"


def _via_fed_node(path: str) -> Request:
    settings = Settings(
        environment=Environment.LOCAL,
        client_ip_source="proxy",
        trusted_proxies=[PROXY, FED_NODE],
        federation_proxy=f"http://{FED_NODE}:1055",
    )
    app = SimpleNamespace(state=SimpleNamespace(settings=settings))
    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": [(b"x-forwarded-for", b"100.101.1.50")],
        "client": (FED_NODE, 1234),
        "app": app,
    }
    return Request(scope)


@pytest.mark.parametrize(
    "path", ["/federation/inbox", "/federation/pair", "/.well-known/agent-card.json"]
)
def test_the_federation_node_is_trusted_on_its_own_paths(path: str) -> None:
    """Review of #323: each peer gets its own bucket on the routes the
    federation node serves."""
    assert client_key(_via_fed_node(path)) == "100.101.1.50"


@pytest.mark.parametrize("path", ["/auth/recover/options", "/app/", "/tasks"])
def test_the_federation_node_is_not_trusted_anywhere_else(path: str) -> None:
    """Defence in depth: if its serve config ever drifted, a forwarded header
    from it on any other route is ignored (keyed by its own address)."""
    assert client_key(_via_fed_node(path)) == FED_NODE


def test_a_second_trusted_proxy_needs_the_federation_proxy() -> None:
    """Coordinator's re-review of #323: without JARVIS_FEDERATION_PROXY the
    federation node can't be told apart, so its X-Forwarded-For would be
    believed on every route. Fail closed: refuse to start."""
    unset = Settings(client_ip_source="proxy", trusted_proxies=[PROXY, FED_NODE])
    with pytest.raises(RuntimeError, match="JARVIS_FEDERATION_PROXY"):
        unset.validate_for_environment()
    # Controls: one proxy needs no federation proxy; two with it start.
    Settings(
        client_ip_source="proxy", trusted_proxies=[PROXY]
    ).validate_for_environment()
    Settings(
        client_ip_source="proxy",
        trusted_proxies=[PROXY, FED_NODE],
        federation_proxy=f"http://{FED_NODE}:1055",
    ).validate_for_environment()
