"""Results the sidecar has already scored (#280), in memory only.

The gateway sends every message of a conversation on every model call, so
without this a long chat is scored again and again (about 1 s per 1,000
words). The detector's model, labels and threshold are fixed for the life
of the process, so a result depends only on the text: it is kept under a
hash of the caller's scope and the text, and only new messages are scored.

* **Scope:** the core sends the owner's id, so one owner's texts never come
  back as a hit for another (a hit is faster, which would tell them the same
  text was seen).
* **Bounded:** at most :data:`MAX_ENTRIES` results and :data:`MAX_BYTES` of
  text; the least recently used go first. Never written to disk, never
  logged: the texts are the owner's.
* **Short-lived:** a result is dropped :data:`TTL_SECONDS` after it was
  stored, used or not (a hit doesn't extend it), so redacted text doesn't
  stay in memory for the life of the process. The server sweeps every
  :data:`SWEEP_SECONDS` even when no request comes.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from collections.abc import Callable

MAX_ENTRIES = 4096
MAX_BYTES = 32 * 1024 * 1024  # the redacted texts kept, as UTF-8
MIN_SCOPE = 1
MAX_SCOPE = 64
TTL_SECONDS = 3600.0
SWEEP_SECONDS = 60.0


def _key(scope: str, text: str) -> bytes:
    h = hashlib.sha256()
    # surrogatepass: a lone surrogate must not hash like the "?" that
    # "replace" would make of it, a different text (review of #280).
    h.update(scope.encode("utf-8", "surrogatepass"))
    h.update(b"\x00")
    h.update(text.encode("utf-8", "surrogatepass"))
    return h.digest()


class ResultCache:
    """Redacted text and kinds per (scope, text), least recently used out."""

    def __init__(
        self,
        max_entries: int = MAX_ENTRIES,
        max_bytes: int = MAX_BYTES,
        *,
        ttl: float = TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        # key -> (redacted, kinds, size in bytes, expires at)
        self._items: OrderedDict[bytes, tuple[str, list[str], int, float]] = (
            OrderedDict()
        )
        self._bytes = 0

    def get(self, scope: str, text: str) -> tuple[str, list[str]] | None:
        key = _key(scope, text)
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            if item[3] <= self._clock():
                del self._items[key]
                self._bytes -= item[2]
                return None
            self._items.move_to_end(key)
            return item[0], list(item[1])

    def sweep(self) -> int:
        """Drop every expired result; returns how many went."""
        with self._lock:
            return self._sweep_locked()

    def _sweep_locked(self) -> int:
        now = self._clock()
        gone = [k for k, item in self._items.items() if item[3] <= now]
        for k in gone:
            self._bytes -= self._items.pop(k)[2]
        return len(gone)

    def put(self, scope: str, text: str, redacted: str, kinds: list[str]) -> None:
        size = len(redacted.encode("utf-8", "replace"))
        if size > self._max_bytes:
            return
        key = _key(scope, text)
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._bytes -= old[2]
            expires = self._clock() + self._ttl
            self._items[key] = (redacted, list(kinds), size, expires)
            self._bytes += size
            if len(self._items) > self._max_entries or self._bytes > self._max_bytes:
                # Expired results go first, before a fresh one is evicted.
                self._sweep_locked()
            while len(self._items) > self._max_entries or self._bytes > self._max_bytes:
                _, (_, _, gone, _) = self._items.popitem(last=False)
                self._bytes -= gone

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)
