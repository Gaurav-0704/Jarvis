"""Copy bytes both ways between two connections, unchanged."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable

CHUNK = 64 * 1024
Observer = Callable[[bytes], None]


async def _copy(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    observe: Observer | None,
    last: list[float],
) -> None:
    while chunk := await reader.read(CHUNK):
        last[0] = time.monotonic()
        if observe is not None:
            observe(chunk)
        writer.write(chunk)
        await writer.drain()
        last[0] = time.monotonic()


async def _watch(last: list[float], idle: float) -> None:
    """Return once nothing has moved either way for ``idle`` seconds."""
    while (left := last[0] + idle - time.monotonic()) > 0:
        await asyncio.sleep(left)


def abort(writer: asyncio.StreamWriter) -> None:
    """Drop a connection at once, without waiting for the peer."""
    writer.transport.abort()


async def close(writer: asyncio.StreamWriter) -> None:
    """Close a connection, ignoring a peer that already went away."""
    writer.close()
    with contextlib.suppress(OSError, asyncio.CancelledError, TimeoutError):
        await asyncio.wait_for(writer.wait_closed(), 5)


async def splice(
    a: tuple[asyncio.StreamReader, asyncio.StreamWriter],
    b: tuple[asyncio.StreamReader, asyncio.StreamWriter],
    *,
    observe: Observer | None = None,
    idle: float | None = None,
) -> None:
    """Copy until either side ends, or nothing moves either way for ``idle``
    seconds, then close both.

    TLS connections can't half-close, so the first end of either direction
    ends the stream. ``observe`` sees every chunk copied; the relay's tests use
    it to show the relay only ever holds ciphertext.
    """
    last = [time.monotonic()]
    tasks = [
        asyncio.create_task(_copy(a[0], b[1], observe, last)),
        asyncio.create_task(_copy(b[0], a[1], observe, last)),
    ]
    if idle is not None:
        tasks.append(asyncio.create_task(_watch(last, idle)))
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, OSError, ConnectionError):
                await task
        await close(a[1])
        await close(b[1])
