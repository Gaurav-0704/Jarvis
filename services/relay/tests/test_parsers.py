"""ClientHello server name, PROXY v2 and the tunnel's auth (#538)."""

from __future__ import annotations

import asyncio
import ssl
import struct
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from jarvis_relay import clienthello, proxy_v2, wire
from jarvis_relay.config import ConfigError, from_dict, parse_listen


def _client_hello(server_name: str | None) -> bytes:
    """A real ClientHello from Python's TLS stack."""
    ctx = ssl.create_default_context()
    if server_name is None:
        ctx.check_hostname = False
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    tls = ctx.wrap_bio(incoming, outgoing, server_hostname=server_name)
    with pytest.raises(ssl.SSLWantReadError):
        tls.do_handshake()
    return outgoing.read()


def _reader(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


def _read_hello(data: bytes) -> tuple[bytes, str]:
    async def go() -> tuple[bytes, str]:
        return await clienthello.read_client_hello(_reader(data))

    return asyncio.run(go())


def test_reads_the_server_name_and_keeps_the_bytes() -> None:
    hello = _client_hello("Jarvis.Example.Test")
    raw, name = _read_hello(hello + b"more bytes")
    assert name == "jarvis.example.test"
    assert raw == hello  # passed on unchanged, nothing after it consumed


def test_a_hello_split_across_records_is_read_whole() -> None:
    hello = _client_hello("jarvis.example.test")
    body = hello[5:]
    split = b"".join(
        struct.pack(">BBBH", 0x16, 3, 1, len(part)) + part
        for part in (body[:40], body[40:])
    )
    raw, name = _read_hello(split)
    assert name == "jarvis.example.test" and raw == split


@pytest.mark.parametrize(
    "data",
    [
        _client_hello(None),  # no SNI
        b"GET / HTTP/1.1\r\nHost: jarvis.example.test\r\n\r\n",  # plaintext
        proxy_v2.build(("203.0.113.7", 1234), ("192.0.2.1", 443))
        + _client_hello("jarvis.example.test"),  # a client's own PROXY header
        b"\x16\x03\x01\x00\x05\x02\x00\x00\x01\x00",  # ServerHello, not ClientHello
    ],
    ids=["no-sni", "plaintext", "client-proxy-header", "not-client-hello"],
)
def test_anything_else_is_refused(data: bytes) -> None:
    with pytest.raises((clienthello.NotClientHelloError, asyncio.IncompleteReadError)):
        _read_hello(data)


def test_a_name_that_is_not_a_host_name_is_refused() -> None:
    hello = bytearray(_client_hello("jarvis.example.test"))
    at = hello.find(b"jarvis.example.test")
    hello[at : at + 6] = b"jar/is"
    with pytest.raises(clienthello.NotClientHelloError):
        _read_hello(bytes(hello))


@pytest.mark.parametrize(
    ("source", "destination", "expected"),
    [
        (("198.51.100.4", 50000), ("192.0.2.1", 443), "198.51.100.4"),
        (("::ffff:198.51.100.4", 50000), ("::ffff:192.0.2.1", 443), "198.51.100.4"),
        (("2001:db8::4", 50000), ("2001:db8::1", 443), "2001:db8::4"),
        (("2001:db8::4", 50000), ("192.0.2.1", 443), "2001:db8::4"),
    ],
)
def test_proxy_v2_round_trip(
    source: tuple[str, int], destination: tuple[str, int], expected: str
) -> None:
    async def go() -> proxy_v2.Address | None:
        return await proxy_v2.read(_reader(proxy_v2.build(source, destination)))

    assert asyncio.run(go()) == proxy_v2.Address(expected, 50000)


def test_proxy_v2_refuses_a_missing_header() -> None:
    async def go() -> None:
        await proxy_v2.read(_reader(_client_hello("jarvis.example.test")))

    with pytest.raises(proxy_v2.BadHeaderError):
        asyncio.run(go())


def test_auth_signature_is_bound_to_every_field() -> None:
    key = Ed25519PrivateKey.generate()
    nonce = bytes(32)
    stream = "ab" * 16
    sig = wire.sign(key, "data", "jarvis.example.test", stream, nonce)
    public = key.public_key()
    assert wire.verify(public, "data", "jarvis.example.test", stream, nonce, sig)
    assert not wire.verify(public, "control", "jarvis.example.test", stream, nonce, sig)
    assert not wire.verify(public, "data", "other.example.test", stream, nonce, sig)
    assert not wire.verify(public, "data", "jarvis.example.test", "cd" * 16, nonce, sig)
    assert not wire.verify(
        public, "data", "jarvis.example.test", stream, b"\x01" * 32, sig
    )
    other = Ed25519PrivateKey.generate().public_key()
    assert not wire.verify(other, "data", "jarvis.example.test", stream, nonce, sig)
    assert not wire.verify(public, "data", "jarvis.example.test", stream, nonce, "zz")


def test_public_key_text_round_trip() -> None:
    public = Ed25519PrivateKey.generate().public_key()
    text = wire.public_key_text(public)
    assert wire.public_key_text(wire.load_public_key(text)) == text
    with pytest.raises(ValueError, match="32 bytes"):
        wire.load_public_key(text[:20])


def test_config_checks() -> None:
    key = wire.public_key_text(Ed25519PrivateKey.generate().public_key())
    good: dict[str, Any] = {
        "relay": {"public_listen": "[::]:443", "tunnel_listen": "127.0.0.1:8443"},
        "laptop": [{"name": "Jarvis.Example.Test", "public_key": key}],
    }
    config = from_dict(good, base=Path("/etc/relay"))
    assert list(config.laptops) == ["jarvis.example.test"]
    assert config.public_listen == ("::", 443)
    twice = {**good, "laptop": good["laptop"] * 2}
    with pytest.raises(ConfigError, match="twice"):
        from_dict(twice, base=config.tunnel_cert.parent)
    bad_key = {**good, "laptop": [{"name": "a.test", "public_key": "nope"}]}
    with pytest.raises(ConfigError, match="public_key"):
        from_dict(bad_key, base=config.tunnel_cert.parent)
    with pytest.raises(ConfigError):
        parse_listen("443")
