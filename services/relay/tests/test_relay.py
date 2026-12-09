"""The relay and the connector end to end, in one process (#538)."""

from __future__ import annotations

import asyncio
import os
import ssl
import stat
from dataclasses import replace
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from relay_rig import (
    NAME,
    OTHER_NAME,
    RELAY_NAME,
    connector_tls,
    hold_stream,
    running,
)

from jarvis_relay import server, wire
from jarvis_relay.pipe import splice
from jarvis_relay.server import Stream
from jarvis_worker.connector import (
    Connector,
    ConnectorConfig,
    ConnectorError,
    RefusedError,
    load_key,
    write_new_key,
)

# Refused means closed or reset, never a timeout (TimeoutError is an OSError).
REFUSED = (ssl.SSLError, ConnectionError, asyncio.IncompleteReadError)


def test_a_request_reaches_the_core_with_the_client_address() -> None:
    async def go() -> None:
        async with running() as rig:
            await rig.start_connector()
            answer = await rig.request("/hello")
            assert answer["request"].startswith("GET /hello HTTP/1.1")
            # The exact client socket, not the relay's own address.
            assert answer["client"] == answer["local"]

    asyncio.run(go())


def test_many_streams_at_once() -> None:
    async def go() -> None:
        async with running() as rig:
            await rig.start_connector()
            # Over four client addresses: one address may have 8 handshakes
            # in flight (MAX_HELLOS_PER_IP).
            answers = await asyncio.gather(
                *(
                    rig.request(f"/{i}", source=f"127.0.0.{1 + i % 4}")
                    for i in range(20)
                )
            )
            assert sorted(a["request"].split()[1] for a in answers) == sorted(
                f"/{i}" for i in range(20)
            )

    asyncio.run(go())


def test_laptop_away_or_unknown_name_closes_at_once() -> None:
    async def go() -> None:
        async with running() as rig:
            with pytest.raises(REFUSED):  # no connector yet
                await rig.request()
            await rig.start_connector()
            ctx = rig.pki.client_tls()
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", rig.relay.public_port
            )
            with pytest.raises(REFUSED):
                await writer.start_tls(ctx, server_hostname=OTHER_NAME)
                await reader.read()
            writer.close()
            assert (await rig.request())["client"]  # the real name still works

    asyncio.run(go())


def test_a_reconnecting_laptop_replaces_its_old_tunnel() -> None:
    async def go() -> None:
        async with running() as rig:
            first = await rig.start_connector()
            second = await rig.start_connector()
            await asyncio.sleep(0.1)
            assert not first.connected.is_set()
            assert second.connected.is_set()
            assert (await rig.request())["client"]

    asyncio.run(go())


def test_removing_a_laptop_from_the_config_drops_its_tunnel() -> None:
    async def go() -> None:
        async with running() as rig:
            connector = await rig.start_connector()
            config = rig.relay._config
            rig.relay.reload(replace(config, laptops={}))
            await asyncio.sleep(0.1)
            assert not connector.connected.is_set()
            with pytest.raises(REFUSED):
                await rig.request()

    asyncio.run(go())


def test_a_connector_with_the_wrong_key_is_refused() -> None:
    async def go() -> None:
        async with running() as rig:
            with pytest.raises(RefusedError):
                await rig.start_connector(Ed25519PrivateKey.generate())

    asyncio.run(go())


def test_keygen_writes_an_owner_only_key_and_never_overwrites(tmp_path: Path) -> None:
    path = tmp_path / "connector.key"
    public = write_new_key(path)
    key = load_key(path)
    assert wire.public_key_text(key.public_key()) == public
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        path.chmod(0o644)
        with pytest.raises(ConnectorError, match="readable by others"):
            load_key(path)
    with pytest.raises(FileExistsError):
        write_new_key(path)


def test_a_bad_challenge_is_a_protocol_error_the_connector_retries() -> None:
    """A garbled nonce must end in ProtocolError (which ``run`` retries), not
    a bare ValueError that would stop the connector for good."""

    async def go() -> None:
        async with running() as rig:
            cert, key = rig.pki.issue(RELAY_NAME, ip="127.0.0.1")
            ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            ctx.load_cert_chain(cert, key)

            async def bad_relay(
                reader: asyncio.StreamReader, writer: asyncio.StreamWriter
            ) -> None:
                await wire.read_frame(reader)
                await wire.write_frame(writer, {"t": "challenge", "nonce": "zz"})
                await reader.read()

            server = await asyncio.start_server(bad_relay, "127.0.0.1", 0, ssl=ctx)
            port = int(server.sockets[0].getsockname()[1])
            connector = Connector(
                ConnectorConfig(
                    relay=("127.0.0.1", port),
                    name=NAME,
                    key=rig.key,
                    target=("127.0.0.1", rig.core_port),
                ),
                connector_tls(rig.pki),
            )
            with pytest.raises(wire.ProtocolError):
                await connector.run_once()
            server.close()

    asyncio.run(go())


def test_streams_per_laptop_are_capped() -> None:
    async def go() -> None:
        async with running() as rig:
            config = rig.relay._config
            rig.relay.reload(replace(config, max_streams_per_laptop=2))  # same key
            await rig.start_connector()
            held = [await hold_stream(rig) for _ in range(2)]
            with pytest.raises(REFUSED):
                await rig.request()  # a third stream is refused
            for _reader, writer in held:
                writer.close()
            await asyncio.sleep(0.2)
            assert (await rig.request())["client"]  # control: room again

    asyncio.run(go())


def test_an_idle_stream_ends_but_a_one_way_stream_does_not() -> None:
    async def pair() -> tuple[Stream, Stream, asyncio.Server]:
        accepted: asyncio.Queue[Stream] = asyncio.Queue()

        async def on(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            await accepted.put((r, w))

        server = await asyncio.start_server(on, "127.0.0.1", 0)
        port = int(server.sockets[0].getsockname()[1])
        near = await asyncio.open_connection("127.0.0.1", port)
        return near, await accepted.get(), server

    async def go() -> None:
        a_out, a_in, s1 = await pair()
        b_out, b_in, s2 = await pair()
        task = asyncio.create_task(splice(a_in, b_in, idle=0.3))
        for _ in range(6):  # data flows one way only, for longer than idle
            a_out[1].write(b"x")
            await a_out[1].drain()
            assert await asyncio.wait_for(b_out[0].readexactly(1), 1) == b"x"
            await asyncio.sleep(0.1)
        assert not task.done()
        await asyncio.wait_for(task, 1)  # then nothing moves: it ends
        assert await asyncio.wait_for(a_out[0].read(), 1) == b""
        for writer in (a_out[1], b_out[1]):
            writer.close()
        s1.close()
        s2.close()

    asyncio.run(go())


def test_the_connector_caps_its_own_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "OPEN_TIMEOUT", 0.5)  # the relay gives up sooner

    async def go() -> None:
        async with running() as rig:
            await rig.start_connector(max_streams=1)
            _reader, writer = await hold_stream(rig)
            with pytest.raises(REFUSED):
                await rig.request()  # the connector won't open a second one
            writer.close()
            await asyncio.sleep(0.2)
            assert (await rig.request())["client"]  # control: room again

    asyncio.run(go())


def test_an_unreadable_key_file_is_a_clean_error(tmp_path: Path) -> None:
    path = tmp_path / "connector.key"
    path.write_bytes(b"not a key")
    path.chmod(0o600)
    with pytest.raises(ConnectorError, match="not an unencrypted PEM key"):
        load_key(path)
