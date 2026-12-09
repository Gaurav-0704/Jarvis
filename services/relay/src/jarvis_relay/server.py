"""The relay: route each client by SNI to its laptop's tunnel, copy bytes.

It never terminates the client's TLS and holds no certificate for a laptop's
name, so it sees ciphertext only (tested, with a TLS-terminating proxy as the
positive control). It logs no payload bytes and no client addresses.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import ssl
from dataclasses import dataclass, field

from jarvis_relay import clienthello, proxy_v2, wire
from jarvis_relay.config import Laptop, RelayConfig
from jarvis_relay.pipe import Observer, close, splice

log = logging.getLogger("jarvis_relay")

CLIENT_HELLO_TIMEOUT = 10.0
TUNNEL_HELLO_TIMEOUT = 10.0
OPEN_TIMEOUT = 10.0
PING_EVERY = 25.0
CONTROL_SILENCE = 75.0
MAX_HANDSHAKES = 1024  # clients still sending their ClientHello


Stream = tuple[asyncio.StreamReader, asyncio.StreamWriter]


@dataclass
class _Control:
    writer: asyncio.StreamWriter
    key_text: str
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def send(self, value: dict[str, object]) -> None:
        async with self.lock:
            await wire.write_frame(self.writer, value)


@dataclass
class _Slot:
    control: _Control | None = None
    pending: dict[str, asyncio.Future[tuple[Stream, asyncio.Event]]] = field(
        default_factory=dict
    )
    streams: int = 0  # pending plus active
    active: set[asyncio.StreamWriter] = field(default_factory=set)
    registrations: int = 0  # control connections accepted (for tests, metrics)


def tunnel_tls(config: RelayConfig) -> ssl.SSLContext:
    """TLS for the tunnel port, with the relay's own certificate."""
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(config.tunnel_cert, config.tunnel_key)
    return ctx


class Relay:
    """Both listeners and the routing table."""

    def __init__(
        self,
        config: RelayConfig,
        *,
        tunnel_ssl: ssl.SSLContext | None = None,
        observe: Observer | None = None,
    ) -> None:
        self._config = config
        self._tunnel_ssl = tunnel_ssl or tunnel_tls(config)
        self._observe = observe
        self._slots: dict[str, _Slot] = {name: _Slot() for name in config.laptops}
        self._handshakes = asyncio.Semaphore(MAX_HANDSHAKES)
        self._servers: list[asyncio.Server] = []

    @property
    def laptops(self) -> dict[str, Laptop]:
        """The laptops in the current config."""
        return self._config.laptops

    def registrations(self, name: str) -> int:
        """How many control connections this name has had accepted."""
        slot = self._slots.get(name)
        return 0 if slot is None else slot.registrations

    async def start(self) -> None:
        """Bind both ports."""
        host, port = self._config.public_listen
        self._servers.append(await asyncio.start_server(self._client, host, port))
        host, port = self._config.tunnel_listen
        self._servers.append(
            await asyncio.start_server(self._tunnel, host, port, ssl=self._tunnel_ssl)
        )

    @property
    def public_port(self) -> int:
        """The bound client port (useful when the config says port 0)."""
        return int(self._servers[0].sockets[0].getsockname()[1])

    @property
    def tunnel_port(self) -> int:
        """The bound tunnel port."""
        return int(self._servers[1].sockets[0].getsockname()[1])

    async def close(self) -> None:
        """Stop listening and drop every tunnel."""
        for server in self._servers:
            server.close()
        for name in list(self._slots):
            await self._drop(name)
        for server in self._servers:
            await server.wait_closed()

    async def reload(self, config: RelayConfig) -> None:
        """Take a new config. A laptop removed or given a new key loses its
        tunnel at once: that is how a stolen connector key is cut off."""
        old = self._config.laptops
        self._config = config
        for name in list(self._slots):
            new = config.laptops.get(name)
            if new is None or new.key_text != old[name].key_text:
                await self._drop(name)
                if new is None:
                    del self._slots[name]
        for name in config.laptops:
            self._slots.setdefault(name, _Slot())
        log.info("config reloaded laptops=%d", len(config.laptops))

    async def _drop(self, name: str) -> None:
        slot = self._slots.get(name)
        if slot is None:
            return
        control, slot.control = slot.control, None
        for future in slot.pending.values():
            future.cancel()
        slot.pending.clear()
        for active in list(slot.active):
            await close(active)
        if control is not None:
            await close(control.writer)
            log.info("connector dropped name=%s", name)

    # --- clients ------------------------------------------------------------------

    async def _client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await self._route(reader, writer)
        except (OSError, ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            await close(writer)

    async def _route(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        if self._handshakes.locked():
            return
        async with self._handshakes:
            try:
                hello, name = await asyncio.wait_for(
                    clienthello.read_client_hello(reader), CLIENT_HELLO_TIMEOUT
                )
            except (clienthello.NotClientHelloError, TimeoutError):
                return  # no PROXY header, no plaintext, no unknown protocol
        slot = self._slots.get(name)
        if slot is None or slot.control is None:
            return  # unknown name or laptop away: close at once (ADR 0030 point 6)
        if slot.streams >= self._config.max_streams_per_laptop:
            return
        slot.streams += 1
        stream_id = secrets.token_hex(16)
        future: asyncio.Future[tuple[Stream, asyncio.Event]] = (
            asyncio.get_running_loop().create_future()
        )
        slot.pending[stream_id] = future
        try:
            await slot.control.send({"t": "open", "stream": stream_id})
            (tunnel, done) = await asyncio.wait_for(future, OPEN_TIMEOUT)
        except (TimeoutError, asyncio.CancelledError, OSError, ConnectionError):
            slot.streams -= 1
            return
        finally:
            slot.pending.pop(stream_id, None)
        slot.active.add(tunnel[1])
        try:
            header = proxy_v2.build(
                writer.get_extra_info("peername"), writer.get_extra_info("sockname")
            )
            tunnel[1].write(header + hello)
            if self._observe is not None:
                self._observe(hello)
            await tunnel[1].drain()
            await splice((reader, writer), tunnel, observe=self._observe)
        finally:
            slot.active.discard(tunnel[1])
            slot.streams -= 1
            done.set()

    # --- tunnels ------------------------------------------------------------------

    async def _tunnel(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await self._tunnel_session(reader, writer)
        except (
            OSError,
            ConnectionError,
            asyncio.IncompleteReadError,
            wire.ProtocolError,
            TimeoutError,
        ):
            pass
        finally:
            await close(writer)

    async def _tunnel_session(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        hello = await asyncio.wait_for(wire.read_frame(reader), TUNNEL_HELLO_TIMEOUT)
        role = hello.get("role")
        name = hello.get("name")
        stream = hello.get("stream", "")
        if (
            hello.get("t") != "hello"
            or hello.get("v") != wire.VERSION
            or role not in ("control", "data")
            or not isinstance(name, str)
            or not isinstance(stream, str)
            or (role == "data" and not wire.STREAM_ID.match(stream))
            or (role == "control" and stream != "")
        ):
            raise wire.ProtocolError("bad hello")
        laptop = self._config.laptops.get(name)
        nonce = secrets.token_bytes(wire.NONCE_BYTES)
        await wire.write_frame(writer, {"t": "challenge", "nonce": nonce.hex()})
        auth = await asyncio.wait_for(wire.read_frame(reader), TUNNEL_HELLO_TIMEOUT)
        sig = auth.get("sig")
        if (
            laptop is None
            or auth.get("t") != "auth"
            or not isinstance(sig, str)
            or not wire.verify(laptop.public_key, role, name, stream, nonce, sig)
        ):
            log.warning("tunnel auth refused role=%s", role)
            return
        await wire.write_frame(writer, {"t": "ok"})
        if role == "control":
            await self._control_session(laptop, reader, writer)
        else:
            await self._data_session(name, stream, reader, writer)

    async def _control_session(
        self,
        laptop: Laptop,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        slot = self._slots[laptop.name]
        if slot.control is not None:  # the laptop reconnected: newest wins
            await close(slot.control.writer)
        control = _Control(writer, laptop.key_text)
        slot.control = control
        slot.registrations += 1
        log.info("connector connected name=%s", laptop.name)
        pinger = asyncio.create_task(self._ping(control))
        try:
            while True:
                frame = await asyncio.wait_for(wire.read_frame(reader), CONTROL_SILENCE)
                if frame["t"] != "pong":
                    raise wire.ProtocolError("unexpected control frame")
        finally:
            pinger.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pinger
            if slot.control is control:
                slot.control = None
                log.info("connector gone name=%s", laptop.name)

    async def _ping(self, control: _Control) -> None:
        with contextlib.suppress(OSError, ConnectionError):
            while True:
                await asyncio.sleep(PING_EVERY)
                await control.send({"t": "ping"})

    async def _data_session(
        self,
        name: str,
        stream: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        slot = self._slots.get(name)
        future = None if slot is None else slot.pending.get(stream)
        if future is None or future.done():
            return  # no client waiting for this id under this name
        done = asyncio.Event()
        future.set_result(((reader, writer), done))
        await done.wait()
