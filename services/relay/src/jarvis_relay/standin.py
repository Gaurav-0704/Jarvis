"""A stand-in for the core behind the connector, for the tests and the rig.

It is NOT the core. It shows what the core will do on the connector's loopback
listener (ADR 0030 point 3): read the relay's PROXY v2 header first, then end
the client's TLS with the laptop's own certificate, then answer one HTTP
request with the client address it was given and the request it read.

Run: ``python -m jarvis_relay.standin <host:port> <cert.pem> <key.pem>``.
"""

from __future__ import annotations

import asyncio
import json
import ssl
import sys
from pathlib import Path

from jarvis_relay import proxy_v2
from jarvis_relay.config import parse_listen
from jarvis_relay.pipe import close

MAX_REQUEST = 16 * 1024


def tls_context(cert: Path, key: Path) -> ssl.SSLContext:
    """Server TLS with the laptop's certificate for its public name."""
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(cert, key)
    ctx.set_alpn_protocols(["http/1.1"])
    return ctx


async def handle(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    ctx: ssl.SSLContext,
) -> None:
    """PROXY v2, then TLS, then one request."""
    try:
        client = await asyncio.wait_for(proxy_v2.read(reader), 10)
        await writer.start_tls(ctx, ssl_handshake_timeout=10)
        request = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
        body = json.dumps(
            {
                "client": None if client is None else f"{client.host}:{client.port}",
                "request": request[:MAX_REQUEST].decode("latin-1"),
            }
        ).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
            + body
        )
        await writer.drain()
    except (
        proxy_v2.BadHeaderError,
        asyncio.IncompleteReadError,
        asyncio.LimitOverrunError,
        ssl.SSLError,
        OSError,
        TimeoutError,
    ):
        pass
    finally:
        await close(writer)


async def serve(host: str, port: int, ctx: ssl.SSLContext) -> asyncio.Server:
    """Start listening (plain TCP: TLS starts after the PROXY header)."""
    return await asyncio.start_server(
        lambda r, w: handle(r, w, ctx), host, port, limit=MAX_REQUEST
    )


async def _main(listen: str, cert: Path, key: Path) -> None:
    host, port = parse_listen(listen)
    server = await serve(host, port, tls_context(cert, key))
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    if len(sys.argv) != 4:  # three arguments
        print(__doc__, file=sys.stderr)
        raise SystemExit(2)
    asyncio.run(_main(sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])))
