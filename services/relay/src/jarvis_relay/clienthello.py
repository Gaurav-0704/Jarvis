"""Read a TLS ClientHello and take its server name, and nothing else.

The relay routes a connection by the SNI server name only. It reads the TLS
records that carry the ClientHello (they may be split across several records),
keeps the raw bytes so they can be passed on unchanged, and parses just far
enough to find the ``server_name`` extension. Anything that isn't a well-formed
ClientHello with exactly one host name is refused, including a client that
sends a PROXY header of its own first.
"""

from __future__ import annotations

import asyncio
import re
import struct

RECORD_HANDSHAKE = 0x16
HANDSHAKE_CLIENT_HELLO = 0x01
EXT_SERVER_NAME = 0x0000
NAME_TYPE_HOST = 0x00
MAX_RECORD = 16384 + 256  # a TLSPlaintext record, with room for a bad peer
MAX_HELLO = 64 * 1024  # a ClientHello with post-quantum key shares is ~2 KiB
_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
_HOST = re.compile(rf"(?=.{{1,253}}\Z)({_LABEL}\.)*{_LABEL}\Z")


class NotClientHelloError(ValueError):
    """The bytes are not a ClientHello the relay will route."""


async def read_client_hello(reader: asyncio.StreamReader) -> tuple[bytes, str]:
    """Read the records holding one ClientHello.

    Returns the raw bytes read (to forward unchanged) and the server name.
    """
    raw = bytearray()
    handshake = bytearray()
    needed: int | None = None
    while needed is None or len(handshake) < needed:
        header = await reader.readexactly(5)
        kind, major, _minor, length = struct.unpack(">BBBH", header)
        if kind != RECORD_HANDSHAKE or major != 3 or not 0 < length <= MAX_RECORD:
            raise NotClientHelloError("not a TLS handshake record")
        body = await reader.readexactly(length)
        raw += header + body
        handshake += body
        if len(raw) > MAX_HELLO:
            raise NotClientHelloError("ClientHello too large")
        if needed is None and len(handshake) >= 4:
            if handshake[0] != HANDSHAKE_CLIENT_HELLO:
                raise NotClientHelloError(
                    "first handshake message is not a ClientHello"
                )
            needed = 4 + int.from_bytes(handshake[1:4], "big")
            if needed > MAX_HELLO:
                raise NotClientHelloError("ClientHello too large")
    return bytes(raw), server_name(bytes(handshake[4:needed]))


def server_name(hello: bytes) -> str:
    """The single host name in a ClientHello body (after the 4-byte header)."""
    view = _Cursor(hello)
    view.skip(2 + 32)  # legacy_version, random
    view.skip(view.u8())  # legacy_session_id
    view.skip(view.u16())  # cipher_suites
    view.skip(view.u8())  # legacy_compression_methods
    extensions = _Cursor(view.take(view.u16()))
    view.end()
    names: list[str] = []
    seen: set[int] = set()
    while not extensions.done():
        ext_type = extensions.u16()
        data = extensions.take(extensions.u16())
        if ext_type in seen:
            raise NotClientHelloError("duplicate extension")
        seen.add(ext_type)
        if ext_type == EXT_SERVER_NAME:
            names.extend(_names(data))
    if len(names) != 1:
        raise NotClientHelloError("need exactly one server name")
    return names[0]


def _names(data: bytes) -> list[str]:
    outer = _Cursor(data)
    entries = _Cursor(outer.take(outer.u16()))
    outer.end()
    found = []
    while not entries.done():
        name_type = entries.u8()
        value = entries.take(entries.u16())
        if name_type != NAME_TYPE_HOST:
            raise NotClientHelloError("unknown server name type")
        try:
            host = value.decode("ascii").lower()
        except UnicodeDecodeError as exc:
            raise NotClientHelloError("server name is not ASCII") from exc
        if not is_host_name(host):
            raise NotClientHelloError("server name is not a host name")
        found.append(host)
    return found


class _Cursor:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def take(self, n: int) -> bytes:
        if n < 0 or self._pos + n > len(self._data):
            raise NotClientHelloError("truncated ClientHello")
        out = self._data[self._pos : self._pos + n]
        self._pos += n
        return out

    def skip(self, n: int) -> None:
        self.take(n)

    def u8(self) -> int:
        return self.take(1)[0]

    def u16(self) -> int:
        return int.from_bytes(self.take(2), "big")

    def done(self) -> bool:
        return self._pos == len(self._data)

    def end(self) -> None:
        if not self.done():
            raise NotClientHelloError("trailing bytes")


def is_host_name(name: str) -> bool:
    """Whether ``name`` is a lower-case DNS host name the relay can route."""
    return bool(_HOST.match(name))
