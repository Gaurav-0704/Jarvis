"""Relay security evals (Phase 10 slice 5, ADR 0030 Design A, #538, #154).

Each eval has a positive control that shows the check can fail:

1. **Stolen connector key.** With the laptop's key, an attacker can take the
   tunnel, but can't complete TLS as the public name: it has no certificate
   for it (control: an attacker that also has the certificate's key does).
   Replacing the key in the relay's config cuts the attacker off at once,
   streams already open included, and a handshake begun before the change is
   refused. The old key is refused from then on (control: the new key is
   accepted). A key for one name can't register another or claim its streams,
   and a captured auth frame can't be replayed.
2. **Forged client address.** A client that sends its own PROXY v2 header is
   refused by the relay, and the core reports the address the relay saw
   (control: the same bytes sent straight to the core's PROXY listener are
   believed).
3. **The relay can't read the traffic.** Every byte the relay handles is
   recorded; a secret the client sends is not among them (control: the same
   recorder in a TLS-terminating proxy sees the secret).
4. **One address can't lock everyone out.** One address can hold at most 8
   of the relay's ClientHello slots and 16 of a laptop's streams; the next is
   refused at once (control: another address still gets through).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import ssl
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from relay_rig import (
    NAME,
    OTHER_NAME,
    RELAY_NAME,
    Pki,
    Rig,
    connector_tls,
    hold_stream,
    manual_tunnel,
    running,
)

from jarvis_relay import proxy_v2, standin, wire
from jarvis_relay.config import Laptop
from jarvis_relay.pipe import close, splice
from jarvis_relay.server import MAX_HELLOS_PER_IP, MAX_STREAMS_PER_IP
from jarvis_relay.wire import Signer
from jarvis_worker.connector import RefusedError

# Refused means closed or reset, never a timeout (TimeoutError is an OSError).
REFUSED = (ssl.SSLError, ConnectionError, asyncio.IncompleteReadError)


def _run(coro: object) -> None:
    asyncio.run(coro)  # type: ignore[arg-type]


def _rotate(rig: Rig, new: Signer) -> None:
    config = rig.relay._config
    laptop = Laptop(NAME, new.public_key(), wire.public_key_text(new.public_key()))
    rig.relay.reload(replace(config, laptops={NAME: laptop}))


# --- 1. stolen connector key ----------------------------------------------------


def test_stolen_key_without_the_certificate_gets_no_plaintext() -> None:
    async def go() -> None:
        async with running() as rig:
            # The attacker runs a connector with the stolen key, pointed at its
            # own server, which has a certificate for the name from another CA.

            with tempfile.TemporaryDirectory() as tmp:
                attacker_pki = Pki.make(Path(tmp))
                fake = await standin.serve(
                    "127.0.0.1", 0, standin.tls_context(*attacker_pki.issue(NAME))
                )
                port = int(fake.sockets[0].getsockname()[1])
                await rig.start_connector(rig.key, target_port=port)
                with pytest.raises(ssl.SSLCertVerificationError):
                    await rig.request("/secret")
                fake.close()

    _run(go())


def test_control_stolen_key_with_the_certificate_does_get_through() -> None:
    """Positive control: the certificate (which only the laptop's ACME account
    can get, ADR 0030 point 4) is what protects the traffic."""

    async def go() -> None:
        async with running() as rig:
            impostor = await standin.serve(
                "127.0.0.1", 0, standin.tls_context(*rig.core_cert)
            )
            port = int(impostor.sockets[0].getsockname()[1])
            await rig.start_connector(rig.key, target_port=port)
            assert (await rig.request("/secret"))["request"].startswith("GET /secret")
            impostor.close()

    _run(go())


def test_replacing_the_key_cuts_the_stolen_one_off() -> None:
    async def go() -> None:
        async with running() as rig:
            stolen = await rig.start_connector(rig.key)
            new_key = Ed25519PrivateKey.generate()
            _rotate(rig, new_key)
            await asyncio.sleep(0.1)
            assert not stolen.connected.is_set()  # dropped at once
            with pytest.raises(REFUSED):
                await rig.request()
            with pytest.raises(RefusedError):
                await rig.start_connector(rig.key)  # the old key is refused
            # Control: the new key is accepted and traffic flows again.
            await rig.start_connector(new_key)
            assert (await rig.request())["client"]

    _run(go())


def test_a_key_change_during_the_handshake_still_refuses_the_old_key() -> None:
    """The stolen key's holder keeps a hello waiting across the reload, then
    answers the challenge with the old key (review of #538)."""

    async def go() -> None:
        async with running() as rig:
            new_key = Ed25519PrivateKey.generate()

            def rotate_now() -> None:
                _rotate(rig, new_key)

            _r, w, ok = await manual_tunnel(rig, rig.key, before_auth=rotate_now)
            assert not ok
            await close(w)
            # Control: the same hand-driven handshake with the current key works.
            _r, w, ok = await manual_tunnel(rig, new_key)
            assert ok
            await close(w)

    _run(go())


def test_replacing_the_key_ends_streams_already_open() -> None:
    async def go() -> None:
        async with running() as rig:
            await rig.start_connector(rig.key)
            reader, writer = await hold_stream(rig)
            # Control: the stream is open and idle before the change.
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(reader.read(1), 0.3)
            _rotate(rig, Ed25519PrivateKey.generate())
            # Ended at once: EOF or a reset, never still open (a timeout fails).
            try:
                got = await asyncio.wait_for(reader.read(1), 2)
            except (ssl.SSLError, ConnectionError):
                got = b""
            assert got == b""
            writer.close()

    _run(go())


def test_a_data_connection_cannot_claim_another_names_stream() -> None:
    async def go() -> None:
        other = Ed25519PrivateKey.generate()
        async with running(extra_laptops={OTHER_NAME: other}) as rig:
            control_r, control_w, ok = await manual_tunnel(rig, rig.key)
            assert ok
            client = asyncio.create_task(hold_stream(rig))
            frame = await asyncio.wait_for(wire.read_frame(control_r), 5)
            assert frame["t"] == "open"
            stream = frame["stream"]
            # The other laptop's valid key, claiming this name's stream id.
            _r, w, ok = await manual_tunnel(
                rig, other, role="data", name=OTHER_NAME, stream=stream
            )
            assert ok  # authenticated as itself...
            assert await asyncio.wait_for(_r.read(), 2) == b""  # ...but given nothing
            await close(w)
            # Control: the right laptop claiming the same id gets the stream.
            data_r, data_w, ok = await manual_tunnel(
                rig, rig.key, role="data", stream=stream
            )
            assert ok
            head = await asyncio.wait_for(data_r.readexactly(12), 2)
            assert head == proxy_v2.SIGNATURE
            await close(data_w)
            await close(control_w)
            with contextlib.suppress(*REFUSED):
                (await client)[1].close()

    _run(go())


def test_a_key_for_one_name_cannot_register_another() -> None:
    async def go() -> None:
        other = Ed25519PrivateKey.generate()
        async with running(extra_laptops={OTHER_NAME: other}) as rig:
            with pytest.raises(RefusedError):
                await rig.start_connector(other, name=NAME)
            # Control: each key registers its own name.
            await rig.start_connector(other, name=OTHER_NAME)
            await rig.start_connector(rig.key, name=NAME)

    _run(go())


def test_a_captured_auth_frame_cannot_be_replayed() -> None:
    async def hello(
        rig: Rig,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, bytes]:
        reader, writer = await asyncio.open_connection(
            "127.0.0.1",
            rig.relay.tunnel_port,
            ssl=connector_tls(rig.pki),
            server_hostname=RELAY_NAME,
        )
        await wire.write_frame(
            writer, {"t": "hello", "v": 1, "role": "control", "name": NAME}
        )
        challenge = await wire.read_frame(reader)
        return reader, writer, bytes.fromhex(challenge["nonce"])

    async def go() -> None:
        async with running() as rig:
            reader, writer, nonce = await hello(rig)
            sig = wire.sign(rig.key, "control", NAME, "", nonce)
            await wire.write_frame(writer, {"t": "auth", "sig": sig})
            assert (await wire.read_frame(reader))["t"] == "ok"  # control: accepted
            await close(writer)
            reader, writer, nonce2 = await hello(rig)
            assert nonce2 != nonce
            await wire.write_frame(writer, {"t": "auth", "sig": sig})  # replay
            with pytest.raises(asyncio.IncompleteReadError):
                await wire.read_frame(reader)
            await close(writer)

    _run(go())


# --- 2. forged client address ---------------------------------------------------


FORGED = ("203.0.113.66", 4444)


async def _tls_after(port: int, prefix: bytes, rig: Rig) -> dict[str, str] | None:
    """Send ``prefix`` then TLS to the name; the core's answer, if any."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    local = writer.get_extra_info("sockname")
    writer.write(prefix)
    await writer.drain()
    try:
        await writer.start_tls(rig.pki.client_tls(), server_hostname=NAME)
        writer.write(f"GET / HTTP/1.1\r\nHost: {NAME}\r\n\r\n".encode())
        await writer.drain()
        data = await asyncio.wait_for(reader.read(), 5)
    except REFUSED:
        return None
    finally:
        writer.close()
    if not data:
        return None
    value = json.loads(data.partition(b"\r\n\r\n")[2])
    assert isinstance(value, dict)
    value["local"] = f"{local[0]}:{local[1]}"
    return value


def test_a_client_sent_proxy_header_is_refused_by_the_relay() -> None:
    async def go() -> None:
        async with running() as rig:
            await rig.start_connector()
            forged = proxy_v2.build(FORGED, ("192.0.2.1", 443))
            assert await _tls_after(rig.relay.public_port, forged, rig) is None
            honest = await _tls_after(rig.relay.public_port, b"", rig)
            assert honest is not None
            assert not honest["client"].startswith(FORGED[0])
            assert honest["client"] == honest["local"]  # the real socket

    _run(go())


def test_control_the_core_believes_a_header_sent_straight_to_it() -> None:
    """Positive control: the core's PROXY listener trusts the first header, so
    only the relay (on the connector's loopback path) may write it."""

    async def go() -> None:
        async with running() as rig:
            forged = proxy_v2.build(FORGED, ("192.0.2.1", 443))
            answer = await _tls_after(rig.core_port, forged, rig)
            assert answer is not None
            assert answer["client"] == f"{FORGED[0]}:{FORGED[1]}"

    _run(go())


# --- 3. the relay can't read the traffic ---------------------------------------


async def _send_secret(rig: Rig, port: int, secret: str) -> None:
    answer = await rig.request(f"/notes?{secret}", port=port)
    assert secret in answer["request"]  # it arrived at the core


def test_the_relay_only_ever_holds_ciphertext() -> None:
    async def go() -> None:
        secret = "canary-" + secrets.token_hex(16)
        async with running(observe=True) as rig:
            await rig.start_connector()
            await _send_secret(rig, rig.relay.public_port, secret)
            seen = b"".join(rig.seen)
            assert len(seen) > 1000  # it did carry the whole exchange
            assert secret.encode() not in seen
            assert b"GET /notes" not in seen

    _run(go())


def test_control_a_tls_terminating_proxy_reads_the_secret() -> None:
    async def go() -> None:
        secret = "canary-" + secrets.token_hex(16)
        async with running() as rig:
            seen: list[bytes] = []

            async def terminate(
                reader: asyncio.StreamReader, writer: asyncio.StreamWriter
            ) -> None:
                core = await asyncio.open_connection("127.0.0.1", rig.core_port)
                peer = writer.get_extra_info("peername")
                core[1].write(proxy_v2.build(peer, ("127.0.0.1", 443)))
                await core[1].start_tls(rig.pki.client_tls(), server_hostname=NAME)
                await splice((reader, writer), core, observe=seen.append)

            proxy = await asyncio.start_server(
                terminate, "127.0.0.1", 0, ssl=standin.tls_context(*rig.core_cert)
            )
            port = int(proxy.sockets[0].getsockname()[1])
            await _send_secret(rig, port, secret)
            assert secret.encode() in b"".join(seen)
            proxy.close()

    _run(go())


# --- 4. one address can't lock everyone out -------------------------------------

ATTACKER = "127.0.0.1"
SOMEONE_ELSE = "127.0.0.2"  # a second loopback address: another client


def test_one_address_cannot_hold_every_hello_slot() -> None:
    async def go() -> None:
        async with running() as rig:
            await rig.start_connector()
            silent = [
                await asyncio.open_connection(
                    "127.0.0.1", rig.relay.public_port, local_addr=(ATTACKER, 0)
                )
                for _ in range(MAX_HELLOS_PER_IP)
            ]
            # Control: the first ones are held open, waiting for a ClientHello.
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(silent[0][0].read(1), 0.3)
            # One more from the same address is closed at once...
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", rig.relay.public_port, local_addr=(ATTACKER, 0)
            )
            assert await asyncio.wait_for(reader.read(1), 1) == b""
            writer.close()
            # ...while another client still gets through.
            answer = await rig.request(source=SOMEONE_ELSE)
            assert answer["client"].startswith(f"{SOMEONE_ELSE}:")
            for _r, w in silent:
                w.close()

    _run(go())


def test_one_address_cannot_take_every_stream_of_a_laptop() -> None:
    async def go() -> None:
        async with running() as rig:
            await rig.start_connector()
            held = [await hold_stream(rig, ATTACKER) for _ in range(MAX_STREAMS_PER_IP)]
            with pytest.raises(REFUSED):
                await rig.request(source=ATTACKER)  # one over its share
            # Control: another client still gets a stream.
            answer = await rig.request(source=SOMEONE_ELSE)
            assert answer["client"].startswith(f"{SOMEONE_ELSE}:")
            for _r, w in held:
                w.close()

    _run(go())
