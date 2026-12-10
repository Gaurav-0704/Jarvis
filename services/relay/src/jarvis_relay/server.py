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
from jarvis_relay.pipe import Observer, abort, close, splice

log = logging.getLogger("jarvis_relay")

CLIENT_HELLO_TIMEOUT = 3.0  # a real client sends its ClientHello at once
TUNNEL_HELLO_TIMEOUT = 10.0
TLS_HANDSHAKE_TIMEOUT = 10.0
OPEN_TIMEOUT = 10.0
STREAM_IDLE = 300.0  # a stream with no bytes either way for 5 minutes ends
PING_EVERY = 25.0
CONTROL_SILENCE = 75.0
MAX_HANDSHAKES = 1024  # clients still sending their ClientHello
MAX_HELLOS_PER_IP = 8  # of those, from one address
MAX_STREAMS_PER_IP = 16  # streams one address may hold to one laptop
MAX_TUNNEL_HANDSHAKES = 256  # tunnel connections not yet authenticated


Stream = tuple[asyncio.StreamReader, asyncio.StreamWriter]


@dataclass
class _Control:
    writer: asyncio.StreamWriter
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def send(self, value: dict[str, object]) -> None:
        async with self.lock:
            await wire.write_frame(self.writer, value)


@dataclass
class _Slot:
    """One laptop name's tunnel state.

    ``epoch`` goes up on every drop (key change or removal). Anything that
    started before a drop (a stream waiting for its data connection, a tunnel
    mid-handshake) checks it again with no ``await`` in between, so a drop
    can't be raced.
    """

    control: _Control | None = None
    pending: dict[str, asyncio.Future[tuple[Stream, asyncio.Event]]] = field(
        default_factory=dict
    )
    streams: int = 0  # pending plus active
    active: set[asyncio.StreamWriter] = field(default_factory=set)
    epoch: int = 0
    registrations: int = 0  # control connections accepted (for tests, metrics)
    by_ip: dict[str, int] = field(default_factory=dict)  # streams per client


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
        self._hellos_by_ip: dict[str, int] = {}
        self._tunnel_handshakes = asyncio.Semaphore(MAX_TUNNEL_HANDSHAKES)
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
            await asyncio.start_server(
                self._tunnel,
                host,
                port,
                ssl=self._tunnel_ssl,
                ssl_handshake_timeout=TLS_HANDSHAKE_TIMEOUT,
            )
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
            self._drop(name)
        for server in self._servers:
            await server.wait_closed()

    def reload(self, config: RelayConfig) -> None:
        """Take a new config. A laptop removed or given a new key loses its
        tunnel and every stream at once: that is how a stolen connector key is
        cut off. Synchronous, so two reloads can't interleave."""
        old = self._config.laptops
        self._config = config
        for name in list(self._slots):
            new = config.laptops.get(name)
            previous = old.get(name)
            if new is None or previous is None or new.key_text != previous.key_text:
                self._drop(name)
                if new is None:
                    del self._slots[name]
        for name in config.laptops:
            self._slots.setdefault(name, _Slot())
        log.info("config reloaded laptops=%d", len(config.laptops))

    def _drop(self, name: str) -> None:
        slot = self._slots.get(name)
        if slot is None:
            return
        slot.epoch += 1
        control, slot.control = slot.control, None
        for future in slot.pending.values():
            future.cancel()
        slot.pending.clear()
        for writer in list(slot.active):
            abort(writer)
        slot.active.clear()
        if control is not None:
            abort(control.writer)
            log.info("connector dropped name=%s", name)

    def _current(self, name: str, laptop: Laptop, epoch: int) -> _Slot | None:
        """The slot, if ``laptop`` (checked before some await) still holds the
        name with the same key and nothing was dropped since."""
        now = self._config.laptops.get(name)
        slot = self._slots.get(name)
        if now is None or now.key_text != laptop.key_text or slot is None:
            return None
        return slot if slot.epoch == epoch else None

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
        peer = writer.get_extra_info("peername")
        local = writer.get_extra_info("sockname")
        if not peer or not local:
            return  # the socket is already gone
        ip = str(proxy_v2.plain(peer[0]))
        got = await self._read_hello(reader, ip)
        if got is None:
            return
        hello, name = got
        slot = self._slots.get(name)
        if slot is None or slot.control is None:
            return  # unknown name or laptop away: close at once (ADR 0030 point 6)
        if slot.streams >= self._config.max_streams_per_laptop:
            return
        if slot.by_ip.get(ip, 0) >= MAX_STREAMS_PER_IP:
            return  # one address can't take a laptop's every stream
        slot.by_ip[ip] = slot.by_ip.get(ip, 0) + 1
        try:
            await self._carry(slot, name, hello, (reader, writer), peer, local)
        finally:
            left = slot.by_ip[ip] - 1
            if left:
                slot.by_ip[ip] = left
            else:
                del slot.by_ip[ip]

    async def _read_hello(
        self, reader: asyncio.StreamReader, ip: str
    ) -> tuple[bytes, str] | None:
        """The ClientHello and its name, within the global and per-address
        limits on clients still sending one."""
        if self._handshakes.locked() or self._hellos_by_ip.get(ip, 0) >= (
            MAX_HELLOS_PER_IP
        ):
            return None
        self._hellos_by_ip[ip] = self._hellos_by_ip.get(ip, 0) + 1
        try:
            async with self._handshakes:
                return await asyncio.wait_for(
                    clienthello.read_client_hello(reader), CLIENT_HELLO_TIMEOUT
                )
        except (clienthello.NotClientHelloError, TimeoutError):
            return None  # no PROXY header, no plaintext, no unknown protocol
        finally:
            left = self._hellos_by_ip[ip] - 1
            if left:
                self._hellos_by_ip[ip] = left
            else:
                del self._hellos_by_ip[ip]

    async def _carry(
        self,
        slot: _Slot,
        name: str,
        hello: bytes,
        client: Stream,
        peer: tuple[str, int],
        local: tuple[str, int],
    ) -> None:
        """Open a data connection and copy the stream both ways."""
        tunnel = await self._open(slot, name)
        if tunnel is None:
            return
        stream, done = tunnel
        try:
            stream[1].write(proxy_v2.build(peer, local) + hello)
            if self._observe is not None:
                self._observe(hello)
            await stream[1].drain()
            await splice(client, stream, observe=self._observe, idle=STREAM_IDLE)
        finally:
            slot.active.discard(stream[1])
            slot.streams -= 1
            done.set()

    async def _open(
        self, slot: _Slot, name: str
    ) -> tuple[Stream, asyncio.Event] | None:
        """Ask the laptop for a data connection. ``None`` if none came; the
        stream count is then already given back. Whatever happens, a data
        connection that arrived gets either handed back or released (``done``
        set), so its session never waits forever."""
        control = slot.control
        if control is None:
            return None
        epoch = slot.epoch
        slot.streams += 1
        stream_id = secrets.token_hex(16)
        future: asyncio.Future[tuple[Stream, asyncio.Event]] = (
            asyncio.get_running_loop().create_future()
        )
        slot.pending[stream_id] = future
        failed: BaseException | None = None
        try:
            await control.send({"t": "open", "stream": stream_id})
            await asyncio.wait({future}, timeout=OPEN_TIMEOUT)
        except (OSError, ConnectionError):
            pass
        except BaseException as exc:  # cancelled: release, then re-raise
            failed = exc
        slot.pending.pop(stream_id, None)
        got = future.result() if future.done() and not future.cancelled() else None
        future.cancel()  # a data connection arriving late finds nothing
        if got is not None and (failed is not None or slot.epoch != epoch):
            abort(got[0][1])  # dropped while it was being set up
            got[1].set()
            got = None
        if got is None:
            slot.streams -= 1
        else:
            slot.active.add(got[0][1])  # no await since the epoch check
        if failed is not None:
            raise failed
        return got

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
        if self._tunnel_handshakes.locked():
            return
        async with self._tunnel_handshakes:
            accepted = await self._authenticate(reader, writer)
        if accepted is None:
            return
        role, name, stream, slot = accepted
        if role == "control":
            await self._control_session(name, slot, reader, writer)
        else:
            await self._data_session(slot, stream, reader, writer)

    async def _authenticate(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> tuple[str, str, str, _Slot] | None:
        """hello, challenge, auth. Returns the slot only if the key is still
        the configured one after the last await, and "ok" is then written with
        no await before the caller registers."""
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
        slot = self._slots.get(name)
        epoch = -1 if slot is None else slot.epoch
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
            return None
        current = self._current(name, laptop, epoch)
        if current is None:  # the key changed while this hello was in flight
            log.warning("tunnel auth refused role=%s (key replaced)", role)
            return None
        writer.write(wire.encode_frame({"t": "ok"}))
        return role, name, stream, current

    async def _control_session(
        self,
        name: str,
        slot: _Slot,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        if slot.control is not None:  # the laptop reconnected: newest wins
            abort(slot.control.writer)
        control = _Control(writer)
        slot.control = control
        slot.registrations += 1
        log.info("connector connected name=%s", name)
        pinger = asyncio.create_task(self._ping(control))
        try:
            await writer.drain()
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
                log.info("connector gone name=%s", name)

    async def _ping(self, control: _Control) -> None:
        with contextlib.suppress(OSError, ConnectionError):
            while True:
                await asyncio.sleep(PING_EVERY)
                await control.send({"t": "ping"})

    async def _data_session(
        self,
        slot: _Slot,
        stream: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        # Only this name's slot is searched: a key for one name can't claim a
        # stream waiting under another.
        future = slot.pending.get(stream)
        if future is None or future.done():
            return  # no client waiting for this id under this name
        done = asyncio.Event()
        future.set_result(((reader, writer), done))
        await writer.drain()
        # The client side now owns the stream and sets ``done`` when it ends,
        # on every path (``_open`` and ``_route``), so this wait is bounded by
        # the stream itself (idle timeout included).
        await done.wait()
