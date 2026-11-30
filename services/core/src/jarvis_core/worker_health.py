"""Whether this process's job worker is alive (#95).

From the logs alone we couldn't tell whether the worker ran: it logged
nothing at start or on an idle tick, so empty checklists and a stopped
worker looked the same. The worker now logs once when it starts, and records
each completed tick here; public ``/health`` reports ``ok``, ``stale`` or
``off`` (no timestamps).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Literal

WorkerStatus = Literal["ok", "stale", "off"]
# A tick runs every JOB_POLL_SECONDS; this many missed ticks make it stale.
STALE_AFTER_TICKS = 3


class WorkerHeartbeat:
    """Completed ticks of one process's job worker."""

    def __init__(
        self,
        enabled: bool,
        poll_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.enabled = enabled
        self.poll_seconds = poll_seconds
        self._clock = clock
        self._last: float | None = None

    def beat(self) -> None:
        """A tick completed (failed ticks don't count)."""
        self._last = self._clock()

    def status(self) -> WorkerStatus:
        """``off`` if this process runs no worker; ``ok`` if a tick completed
        recently; ``stale`` otherwise (including before the first tick)."""
        if not self.enabled:
            return "off"
        if self._last is None:
            return "stale"
        late = self._clock() - self._last > STALE_AFTER_TICKS * self.poll_seconds
        return "stale" if late else "ok"
