"""Rate limits for the public auth endpoints (#15, ADR 0013).

Each public route belongs to a bucket. A request is allowed only if both its
client IP and the bucket as a whole are under their limits for the sliding
window. A request refused by its IP's limit is not counted against the global
one, so a single address can't use up the global budget and lock everyone out;
it takes many addresses to reach the global cap.

Client IP: in staging and production the core is only reachable through
Railway's edge, which overwrites ``X-Real-IP`` on every request (a client's
own copy is replaced, not appended to). So deployed apps read that header and
nothing else; locally the socket peer is used. A request without the header
falls into one shared "unknown" key, never a free pass.

The limiter is in process memory. Railway runs one replica; during a deploy
overlap two processes each keep their own window, so the effective limit is
at most twice the configured one for that minute. Tracked keys are bounded
(least recently used first out), so a flood of addresses can't grow memory.
Client IPs are never logged or stored.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass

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

LIMITS: dict[str, Limit] = {
    CEREMONY: Limit(per_ip=30, global_=300, window_seconds=60),
    RECOVERY: Limit(per_ip=5, global_=20, window_seconds=15 * 60),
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

    def check(self, bucket: str, client: str) -> int | None:
        """Record a hit and return ``None``, or return seconds to wait (429)."""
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
            overall = self._global[bucket]
            overall.prune(now, limit.window_seconds)
            if len(overall.hits) >= limit.global_:
                return overall.retry_after(now, limit.window_seconds)
            window.hits.append(now)
            overall.hits.append(now)
            return None


def client_key(request: Request) -> str:
    """The client IP used for limits (see the module docstring)."""
    header: str | None = request.app.state.settings.client_ip_header()
    if header is not None:
        value = request.headers.get(header, "").strip()
        return value[:64] if value else UNKNOWN_CLIENT
    return request.client.host if request.client else UNKNOWN_CLIENT


def rate_limited(bucket: str) -> Callable[[Request], None]:
    """A route dependency that answers 429 (with Retry-After) over the limit."""
    if bucket not in LIMITS:
        msg = f"unknown rate-limit bucket {bucket!r}"
        raise ValueError(msg)

    def dependency(request: Request) -> None:
        limiter: RateLimiter = request.app.state.rate_limiter
        wait = limiter.check(bucket, client_key(request))
        if wait is not None:
            logger.warning("auth rate limited", extra={"bucket": bucket})
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "too many requests",
                headers={"Retry-After": str(wait)},
            )

    return dependency
