"""Rate limits for the public auth endpoints (#15, ADR 0013).

Each public route belongs to a bucket. A request is allowed only if both its
client IP and the bucket as a whole are under their limits for the sliding
window. A request refused by its IP's limit is not counted against the global
one, so a single address can't use up the global budget and lock everyone out.
The global caps are backstops set at 50 addresses' worth: a flood from fewer
addresses than that can't lock the owner out of sign-in or recovery (the
per-address limit and, for recovery, the code's entropy do the real work).

IPv6 clients are keyed by their /64 network, since one host commonly holds a
whole /64 and could otherwise rotate addresses past the per-address limit.

Client IP: in staging and production the core is only reachable through
Railway's edge, which overwrites ``X-Real-IP`` on every request (a client's
own copy is replaced, not appended to). So deployed apps read that header and
nothing else; locally the socket peer is used. A request without the header
falls into one shared "unknown" key, never a free pass.

The laptop host behind its tailnet sidecar (#201, ADR 0032) uses "proxy":
the rightmost ``X-Forwarded-For`` entry, believed only when the socket peer
is one of ``JARVIS_TRUSTED_PROXIES`` (exact addresses). Any other peer, or
a proxied request without the header, is keyed by the socket peer.

The limiter is in process memory. Railway runs one replica; during a deploy
overlap two processes each keep their own window, so the effective limit is
at most twice the configured one for that minute. Tracked keys are bounded
(least recently used first out), so a flood of addresses can't grow memory.
Client IPs are never logged or stored.
"""

from __future__ import annotations

import ipaddress
import logging
import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request, status

logger = logging.getLogger(__name__)

UNKNOWN_CLIENT = "unknown"
MAX_TRACKED_KEYS = 10_000


@dataclass(frozen=True)
class Limit:
    """``per_ip`` and ``global_`` requests per ``window_seconds``."""

    per_ip: int
    global_: int
    window_seconds: float


# Passkey ceremonies: an owner signing in uses two requests per attempt.
CEREMONY = "ceremony"
# Recovery-code redemption: strict, since a code is a credential (#16).
RECOVERY = "recovery"
# Link-code redemption (#45): strict, like recovery (a code is a credential).
LINK = "link"
# The new device waiting for the owner to confirm: one request every 2-3 s.
# Keyed by client address for claims that don't name a live link with the
# key that registered it (unknown ids, another key, no proof).
LINK_POLL = "link_poll"
# A claim that names a live (unexpired) link and proves its key (#239): keyed
# by the link, not the address, so clients sharing one address (a carrier NAT,
# an office) don't use up each other's polling. No global cap: each key is a
# link a device redeemed with its code (under LINK's global cap) and proved
# with its key, and it counts only until the link expires (minutes).
LINK_CLAIM = "link_claim"
# Every claim, first: a high per-address ceiling (fifteen devices linking at
# once behind one address) and a global cap, both checked before the route
# looks the link up or checks a signature, so no flood (one address or many)
# drives database reads past them. A distributed flood can use up the global
# cap and refuse real claims too, as LINK_POLL's did before #239, but only at
# three times that rate.
LINK_CLAIM_CEILING = "link_claim_ceiling"
#
# Link-code redemption (LINK) stays keyed by address. Exempting a request
# whose code names a real link would answer it differently from a guess (a
# 401 instead of a 429), telling a guesser which codes exist, and would run
# the secret check for a flood the limiter now refuses cheaply.

# The public federation agent card (Phase 10, ADR 0034): fixed text, but
# served without a session, so it is limited like a ceremony.
FEDERATION_CARD = "federation_card"
# The federation inbox: peers send a few envelopes a minute at most.
FEDERATION_INBOX = "federation_inbox"
# The pre-pairing route: an invite code is a credential (like link codes).
# Its global cap applies only to requests whose lookup names no open invite
# (#354): a flood can't block a real invite's pairing. The route checks it
# itself (see ``over_global``) and refuses like any other pairing refusal.
FEDERATION_PAIR = "federation_pair"

LIMITS: dict[str, Limit] = {
    FEDERATION_CARD: Limit(per_ip=30, global_=1500, window_seconds=60),
    FEDERATION_INBOX: Limit(per_ip=60, global_=3000, window_seconds=60),
    FEDERATION_PAIR: Limit(per_ip=10, global_=250, window_seconds=15 * 60),
    CEREMONY: Limit(per_ip=30, global_=1500, window_seconds=60),
    RECOVERY: Limit(per_ip=5, global_=250, window_seconds=15 * 60),
    LINK: Limit(per_ip=5, global_=250, window_seconds=15 * 60),
    LINK_POLL: Limit(per_ip=40, global_=2000, window_seconds=60),
    # Per link (per_ip is per link here); no global cap (use_global=False).
    LINK_CLAIM: Limit(per_ip=40, global_=0, window_seconds=60),
    LINK_CLAIM_CEILING: Limit(per_ip=300, global_=6000, window_seconds=60),
}


class _Window:
    """Timestamps of allowed hits in the current window, newest last."""

    __slots__ = ("hits",)

    def __init__(self) -> None:
        self.hits: deque[float] = deque()

    def prune(self, now: float, window: float) -> None:
        while self.hits and self.hits[0] <= now - window:
            self.hits.popleft()

    def retry_after(self, now: float, window: float) -> int:
        return max(1, math.ceil(self.hits[0] + window - now)) if self.hits else 1


class RateLimiter:
    """Sliding-window limits per bucket, per client key and global."""

    def __init__(
        self,
        limits: dict[str, Limit] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = MAX_TRACKED_KEYS,
    ) -> None:
        self._limits = dict(limits or LIMITS)
        self._clock = clock
        self._max_keys = max_keys
        self._lock = threading.Lock()
        self._per_key: OrderedDict[tuple[str, str], _Window] = OrderedDict()
        self._global: dict[str, _Window] = {b: _Window() for b in self._limits}

    def check(self, bucket: str, client: str, *, use_global: bool = True) -> int | None:
        """Record a hit and return ``None``, or return seconds to wait (429).
        With ``use_global=False`` only the client's own limit applies; the
        caller decides about the global one with :meth:`over_global`."""
        limit = self._limits[bucket]
        now = self._clock()
        with self._lock:
            key = (bucket, client)
            window = self._per_key.get(key)
            if window is None:
                window = _Window()
                self._per_key[key] = window
                while len(self._per_key) > self._max_keys:
                    self._per_key.popitem(last=False)
            else:
                self._per_key.move_to_end(key)
            window.prune(now, limit.window_seconds)
            if len(window.hits) >= limit.per_ip:
                return window.retry_after(now, limit.window_seconds)
            if not use_global:
                window.hits.append(now)
                return None
            overall = self._global[bucket]
            overall.prune(now, limit.window_seconds)
            if len(overall.hits) >= limit.global_:
                return overall.retry_after(now, limit.window_seconds)
            window.hits.append(now)
            overall.hits.append(now)
            return None

    def over_global(self, bucket: str) -> bool:
        """Whether ``bucket``'s global cap is used up; records a hit if not."""
        limit = self._limits[bucket]
        now = self._clock()
        with self._lock:
            overall = self._global[bucket]
            overall.prune(now, limit.window_seconds)
            if len(overall.hits) >= limit.global_:
                return True
            overall.hits.append(now)
            return False


def _normalise(value: str, *, whole_ipv6: bool = False) -> str:
    """An IPv4 address as is; an IPv6 address as its /64 (or whole, for
    tailnet addresses: every device in a tailnet shares one /64, #201);
    anything that isn't an address as one shared "unknown" key (never a
    free pass)."""
    try:
        ip = ipaddress.ip_address(value.strip())
    except ValueError:
        return UNKNOWN_CLIENT
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        if whole_ipv6:
            return str(ip)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


# The routes the federation node serves (infra/laptop/tailscale/serve-fed.json): the
# inbox, the agent card and the pairing route (Phase 10 slice 3). Its
# X-Forwarded-For is believed on these alone. A test checks each is a route
# the app serves, so the list never runs ahead of the code.
FEDERATION_PATHS = frozenset(
    {"/federation/inbox", "/federation/pair", "/.well-known/agent-card.json"}
)


def _federation_node(settings: Any) -> str | None:
    """The federation node's address: the host of its outbound proxy."""
    url: str | None = getattr(settings, "federation_proxy", None)
    if not url:
        return None
    from urllib.parse import urlsplit

    return urlsplit(url).hostname


def _forwarded_for(request: Request) -> str | None:
    """The client address a trusted proxy reports (#201): the rightmost
    X-Forwarded-For entry, the one the proxy itself appended, and only when
    the socket peer is one of the trusted proxies. Anything a client puts
    further left is ignored. ``None`` when the proxy sent no header."""
    settings = request.app.state.settings
    peer = request.client.host if request.client else ""
    if peer not in settings.trusted_proxies:
        return None
    if peer == _federation_node(settings) and request.url.path not in FEDERATION_PATHS:
        # The federation node (Phase 10) is trusted only for the routes it
        # serves: if its serve config ever drifted, any other route it
        # forwarded would be keyed by its own address, not a header.
        return None
    values = request.headers.getlist("x-forwarded-for")
    if not values:
        _note_proxy_header(present=False)
        return None
    _note_proxy_header(present=True)
    return values[-1].split(",")[-1]


_proxy_header_noted: set[bool] = set()


def _note_proxy_header(*, present: bool) -> None:
    """Log once per process whether the proxy sends the header, so the
    owner can confirm per-client limits work (no address is logged)."""
    if present not in _proxy_header_noted:
        _proxy_header_noted.add(present)
        logger.info(
            "trusted proxy client address",
            extra={"x_forwarded_for_present": present},
        )


def client_key(request: Request) -> str:
    """The client key used for limits (see the module docstring)."""
    settings = request.app.state.settings
    if settings.client_ip_source == "proxy":
        forwarded = _forwarded_for(request)
        if forwarded is not None:
            # Set by the tailnet proxy: one address per device, IPv6 too.
            return _normalise(forwarded, whole_ipv6=True)
        # Not from the proxy, or no header: the socket peer (never a free pass).
        return _normalise(request.client.host) if request.client else UNKNOWN_CLIENT
    header: str | None = settings.client_ip_header()
    if header is not None:
        return _normalise(request.headers.get(header, ""))
    return _normalise(request.client.host) if request.client else UNKNOWN_CLIENT


def rate_limited(bucket: str, *, use_global: bool = True) -> Callable[[Request], None]:
    """A route dependency that answers 429 (with Retry-After) over the limit.
    ``use_global=False``: the client's own limit only (the route applies the
    global one itself)."""
    if bucket not in LIMITS:
        msg = f"unknown rate-limit bucket {bucket!r}"
        raise ValueError(msg)

    def dependency(request: Request) -> None:
        enforce(request, bucket, client_key(request), use_global=use_global)

    return dependency


def enforce(
    request: Request, bucket: str, key: str, *, use_global: bool = True
) -> None:
    """Record a hit for ``key`` in ``bucket``, or answer 429 (with
    Retry-After) over the limit. Routes that key by something other than the
    client address (#239) call this themselves."""
    limiter: RateLimiter = request.app.state.rate_limiter
    wait = limiter.check(bucket, key, use_global=use_global)
    if wait is not None:
        logger.warning("auth rate limited", extra={"bucket": bucket})
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many requests",
            headers={"Retry-After": str(wait)},
        )
