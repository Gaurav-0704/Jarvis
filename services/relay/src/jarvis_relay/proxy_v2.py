"""PROXY protocol version 2: the client's address, in front of each stream.

The relay writes one header before the client's bytes. The laptop side reads
it and must trust it only on the connector's loopback listener (ADR 0030
point 3): anything else could forge it. The client itself can't put a header
of its own in front, because the relay refuses any stream that doesn't start
with a TLS ClientHello (:mod:`.clienthello`).

Spec: https://www.haproxy.org/download/2.9/doc/proxy-protocol.txt section 2.2.
"""

from __future__ import annotations

import asyncio
import ipaddress
import struct
from dataclasses import dataclass

SIGNATURE = b"\r\n\r\n\x00\r\nQUIT\n"
_VERSION_PROXY = 0x21  # version 2, command PROXY
_VERSION_LOCAL = 0x20  # version 2, command LOCAL
_TCP4 = 0x11
_TCP6 = 0x21
MAX_LENGTH = 512  # addresses plus any TLVs; the relay sends none


class BadHeaderError(ValueError):
    """Not a valid PROXY v2 header."""


@dataclass(frozen=True)
class Address:
    """The client's address as the relay saw it."""

    host: str
    port: int


IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


def _plain(host: str) -> IPAddress:
    """The address, with an IPv4-mapped IPv6 address turned back into IPv4."""
    ip = ipaddress.ip_address(host.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def build(source: tuple[str, int], destination: tuple[str, int]) -> bytes:
    """A PROXY v2 header for a TCP stream from ``source`` to ``destination``."""
    src = _plain(source[0])
    dst = _plain(destination[0])
    if isinstance(src, ipaddress.IPv4Address):
        if not isinstance(dst, ipaddress.IPv4Address):
            dst = ipaddress.IPv4Address(0)  # a v6 listener; the port still tells
        body = src.packed + dst.packed + struct.pack(">HH", source[1], destination[1])
        family = _TCP4
    else:
        if isinstance(dst, ipaddress.IPv4Address):
            dst = ipaddress.IPv6Address(f"::ffff:{dst}")
        body = src.packed + dst.packed + struct.pack(">HH", source[1], destination[1])
        family = _TCP6
    return SIGNATURE + struct.pack(">BBH", _VERSION_PROXY, family, len(body)) + body


async def read(reader: asyncio.StreamReader) -> Address | None:
    """Read one header. ``None`` for a LOCAL header (no client address)."""
    head = await reader.readexactly(16)
    if head[:12] != SIGNATURE:
        raise BadHeaderError("no PROXY v2 signature")
    version, family, length = struct.unpack(">BBH", head[12:])
    if length > MAX_LENGTH:
        raise BadHeaderError("header too long")
    body = await reader.readexactly(length)
    if version == _VERSION_LOCAL:
        return None
    if version != _VERSION_PROXY:
        raise BadHeaderError("unknown version or command")
    if family == _TCP4 and length >= 12:
        host = str(ipaddress.IPv4Address(body[0:4]))
        (port,) = struct.unpack(">H", body[8:10])
    elif family == _TCP6 and length >= 36:
        host = str(_plain(str(ipaddress.IPv6Address(body[0:16]))))
        (port,) = struct.unpack(">H", body[32:34])
    else:
        raise BadHeaderError("unsupported address family")
    return Address(host, port)
