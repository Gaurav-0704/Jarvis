"""Drop the relay's PROXY v2 header and pass the rest on unchanged (#538).

The rig puts this in front of lego's TLS-ALPN-01 responder on the laptop while
it gets the certificate through the relay. Rig only, not shipped code.

    python strip_proxy.py <listen host:port> <upstream host:port>
"""

from __future__ import annotations

import asyncio
import sys

from jarvis_relay import proxy_v2
from jarvis_relay.config import parse_listen
from jarvis_relay.pipe import close, splice


async def _strip(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    upstream: tuple[str, int],
) -> None:
    try:
        await asyncio.wait_for(proxy_v2.read(reader), 10)
        far = await asyncio.wait_for(asyncio.open_connection(*upstream), 10)
    except (
        proxy_v2.BadHeaderError,
        asyncio.IncompleteReadError,
        OSError,
        TimeoutError,
    ):
        await close(writer)
        return
    await splice((reader, writer), far)


async def main(listen: str, upstream: str) -> None:
    """Serve until killed."""
    host, port = parse_listen(listen)
    target = parse_listen(upstream)
    server = await asyncio.start_server(lambda r, w: _strip(r, w, target), host, port)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
