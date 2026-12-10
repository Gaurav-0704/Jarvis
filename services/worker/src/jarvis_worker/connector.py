"""The connector: outbound control and data connections to the relay.

```toml
[connector]
relay = "relay.example.org:8443"   # the relay's tunnel port (its own name)
relay_ca = ""                      # optional CA file; empty = the system's roots
name = "jarvis.example.org"        # this laptop's public name
key_file = "/run/secrets/relay_connector_key"
target = "127.0.0.1:8443"          # the core's loopback PROXY-v2 listener
max_streams = 256                  # optional; match the relay's max_streams_per_laptop
```
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
import ssl
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from jarvis_relay import clienthello, wire
from jarvis_relay.config import parse_listen
from jarvis_relay.pipe import close, splice
from jarvis_relay.wire import Signer

log = logging.getLogger("jarvis_worker.connector")

HELLO_TIMEOUT = 10.0
CONTROL_SILENCE = 75.0  # the relay pings every 25 s
BACKOFF_FIRST = 1.0
BACKOFF_MAX = 60.0


class ConnectorError(ValueError):
    """Bad connector config or key file."""


class RefusedError(ConnectionError):
    """The relay refused this connector's hello (wrong key or name)."""


@dataclass(frozen=True)
class ConnectorConfig:
    """What the connector needs; see the module docstring."""

    relay: tuple[str, int]
    name: str
    key: Signer
    target: tuple[str, int]
    relay_ca: Path | None = None
    max_streams: int = 256  # match the relay's max_streams_per_laptop


def load_key(path: Path) -> Ed25519PrivateKey:
    """The connector's private key (PKCS#8 PEM, readable by the owner only)."""
    try:
        mode = path.stat().st_mode
        data = path.read_bytes()
    except OSError as exc:
        raise ConnectorError(f"cannot read key file {path}: {exc}") from exc
    if os.name == "posix" and mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise ConnectorError(f"key file {path} must not be readable by others")
    try:
        key = serialization.load_pem_private_key(data, password=None)
    except (ValueError, TypeError) as exc:  # not PEM, or encrypted
        raise ConnectorError(f"key file {path} is not an unencrypted PEM key") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise ConnectorError("the connector key must be Ed25519")
    return key


def write_new_key(path: Path) -> str:
    """Make a key at ``path`` (never overwriting) and return the public key
    line for the relay's config."""
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(pem)
    return wire.public_key_text(key.public_key())


def load_config(path: Path) -> ConnectorConfig:
    """Read the ``[connector]`` table."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConnectorError(f"cannot read {path}: {exc}") from exc
    table = data.get("connector")
    if not isinstance(table, dict):
        raise ConnectorError("missing [connector]")
    name = str(table.get("name", "")).lower()
    if not clienthello.is_host_name(name):
        raise ConnectorError(f"name {name!r} is not a host name")
    ca = str(table.get("relay_ca", ""))
    max_streams = table.get("max_streams", 256)
    if not isinstance(max_streams, int) or not 0 < max_streams <= 4096:
        raise ConnectorError("max_streams must be 1-4096")
    try:
        relay = parse_listen(str(table.get("relay", "")))
        target = parse_listen(str(table.get("target", "")))
    except ValueError as exc:
        raise ConnectorError(str(exc)) from exc
    return ConnectorConfig(
        relay=relay,
        name=name,
        key=load_key(path.parent / str(table.get("key_file", ""))),
        target=target,
        relay_ca=(path.parent / ca) if ca else None,
        max_streams=max_streams,
    )


def relay_tls(config: ConnectorConfig) -> ssl.SSLContext:
    """TLS to the relay, checking the relay's own certificate and name."""
    ctx = ssl.create_default_context(
        cafile=str(config.relay_ca) if config.relay_ca else None
    )
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    return ctx


class Connector:
    """Keeps a control connection up and serves each stream the relay opens."""

    def __init__(self, config: ConnectorConfig, ctx: ssl.SSLContext | None = None):
        self._config = config
        self._ctx = ctx or relay_tls(config)
        self._streams: set[asyncio.Task[None]] = set()
        self.connected = asyncio.Event()

    async def _dial(
        self, role: wire.Role, stream: str = ""
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        host, port = self._config.relay
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, ssl=self._ctx), HELLO_TIMEOUT
        )
        try:
            await wire.write_frame(
                writer,
                {
                    "t": "hello",
                    "v": wire.VERSION,
                    "role": role,
                    "name": self._config.name,
                    "stream": stream,
                },
            )
            challenge = await asyncio.wait_for(wire.read_frame(reader), HELLO_TIMEOUT)
            try:
                nonce = bytes.fromhex(str(challenge.get("nonce", "")))
            except ValueError as exc:
                raise wire.ProtocolError("challenge nonce is not hex") from exc
            if challenge["t"] != "challenge":
                raise wire.ProtocolError("expected a challenge")
            sig = wire.sign(self._config.key, role, self._config.name, stream, nonce)
            await wire.write_frame(writer, {"t": "auth", "sig": sig})
            ok = await asyncio.wait_for(wire.read_frame(reader), HELLO_TIMEOUT)
        except asyncio.IncompleteReadError as exc:
            await close(writer)
            raise RefusedError("the relay closed the tunnel during its hello") from exc
        except BaseException:
            await close(writer)
            raise
        if ok.get("t") != "ok":
            await close(writer)
            raise RefusedError("the relay did not accept the hello")
        return reader, writer

    async def run_once(self) -> None:
        """One control connection, until it ends."""
        reader, writer = await self._dial("control")
        self.connected.set()
        log.info("connected to the relay")
        try:
            while True:
                frame = await asyncio.wait_for(wire.read_frame(reader), CONTROL_SILENCE)
                if frame["t"] == "ping":
                    await wire.write_frame(writer, {"t": "pong"})
                elif frame["t"] == "open" and wire.STREAM_ID.match(
                    str(frame.get("stream", ""))
                ):
                    if len(self._streams) >= self._config.max_streams:
                        log.warning("stream refused: at max_streams")
                        continue  # the relay gives up on it after its timeout
                    task = asyncio.create_task(self._serve(str(frame["stream"])))
                    self._streams.add(task)
                    task.add_done_callback(self._streams.discard)
                else:
                    raise wire.ProtocolError("unexpected control frame")
        finally:
            self.connected.clear()
            await close(writer)

    async def run(self) -> None:
        """Run forever, reconnecting with capped, jittered backoff."""
        delay = BACKOFF_FIRST
        while True:
            try:
                await self.run_once()
                delay = BACKOFF_FIRST
            except (
                OSError,
                ConnectionError,
                TimeoutError,
                asyncio.IncompleteReadError,
                wire.ProtocolError,
                ssl.SSLError,
            ) as exc:
                log.warning("relay connection ended: %s", type(exc).__name__)
            await asyncio.sleep(delay * (0.5 + secrets.randbelow(1000) / 1000))
            delay = min(delay * 2, BACKOFF_MAX)

    async def stop(self) -> None:
        """Cancel every open stream."""
        for task in list(self._streams):
            task.cancel()
        for task in list(self._streams):
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _serve(self, stream: str) -> None:
        try:
            tunnel = await self._dial("data", stream)
        except (OSError, ConnectionError, TimeoutError, wire.ProtocolError):
            return
        try:
            host, port = self._config.target
            local = await asyncio.wait_for(
                asyncio.open_connection(host, port), HELLO_TIMEOUT
            )
        except (OSError, TimeoutError):
            await close(tunnel[1])
            return
        await splice(tunnel, local)
