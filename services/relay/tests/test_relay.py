"""The relay and the connector end to end, in one process (#538)."""

from __future__ import annotations

import asyncio
import os
import ssl
import stat
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from relay_rig import OTHER_NAME, running

from jarvis_relay import wire
from jarvis_worker.connector import (
    ConnectorError,
    RefusedError,
    load_key,
    write_new_key,
)

REFUSED = (ssl.SSLError, ConnectionError, OSError, asyncio.IncompleteReadError)


def test_a_request_reaches_the_core_with_the_client_address() -> None:
    async def go() -> None:
        async with running() as rig:
            await rig.start_connector()
            answer = await rig.request("/hello")
            assert answer["request"].startswith("GET /hello HTTP/1.1")
            host, _, port = answer["client"].rpartition(":")
            assert host == "127.0.0.1" and int(port) > 0

    asyncio.run(go())


def test_many_streams_at_once() -> None:
    async def go() -> None:
        async with running() as rig:
            await rig.start_connector()
            answers = await asyncio.gather(*(rig.request(f"/{i}") for i in range(20)))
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
            await rig.relay.reload(type(config)(**{**config.__dict__, "laptops": {}}))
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
