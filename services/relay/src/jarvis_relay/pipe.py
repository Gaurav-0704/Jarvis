"""Copy bytes both ways between two connections, unchanged."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable

CHUNK = 64 * 1024
Observer = Callable[[bytes], None]


async def _copy(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    observe: Observer | None,
) -> None:
    while chunk := await reader.read(CHUNK):
        if observe is not None:
            observe(chunk)
        writer.write(chunk)
        await writer.drain()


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
) -> None:
    """Copy until either side ends, then close both.

    TLS connections can't half-close, so the first end of either direction
    ends the stream. ``observe`` sees every chunk copied; the relay's tests use
    it to show the relay only ever holds ciphertext.
    """
    tasks = [
        asyncio.create_task(_copy(a[0], b[1], observe)),
        asyncio.create_task(_copy(b[0], a[1], observe)),
    ]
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
