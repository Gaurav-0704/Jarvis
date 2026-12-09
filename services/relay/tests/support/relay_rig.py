"""In-process rig for the relay tests and evals: real sockets, real TLS.

Everything secret is made at run time (a throwaway CA, certificates, Ed25519
keys); nothing is committed. Parts:

- a **CA** that signs the relay's own tunnel certificate and the laptop's
  certificate for its public name (standing in for the ACME CA);
- the **relay** (:class:`jarvis_relay.server.Relay`);
- the **connector** (:class:`jarvis_worker.connector.Connector`);
- the **stand-in core** (:mod:`jarvis_relay.standin`);
- a **client** that speaks TLS to the public name through the relay.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import ipaddress
import json
import ssl
import tempfile
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID

from jarvis_relay import standin, wire
from jarvis_relay.config import Laptop, RelayConfig
from jarvis_relay.server import Relay
from jarvis_worker.connector import Connector, ConnectorConfig

NAME = "jarvis.example.test"
OTHER_NAME = "other.example.test"
RELAY_NAME = "relay.example.test"


@dataclass
class Pki:
    """A throwaway CA and the files it signed."""

    root: Path
    ca_key: ec.EllipticCurvePrivateKey
    ca_cert: x509.Certificate

    @classmethod
    def make(cls, root: Path) -> Pki:
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test CA")])
        now = dt.datetime.now(dt.UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                critical=False,
            )
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .sign(key, hashes.SHA256())
        )
        (root / "ca.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        return cls(root, key, cert)

    @property
    def ca_file(self) -> Path:
        return self.root / "ca.pem"

    def issue(self, host: str, *, ip: str | None = None) -> tuple[Path, Path]:
        """A leaf certificate and key for ``host`` (and ``ip``, if given)."""
        names: list[x509.GeneralName] = [x509.DNSName(host)]
        if ip is not None:
            names.append(x509.IPAddress(ipaddress.ip_address(ip)))
        key = ec.generate_private_key(ec.SECP256R1())
        now = dt.datetime.now(dt.UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
            .issuer_name(self.ca_cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName(names), critical=False)
            .add_extension(
                x509.BasicConstraints(ca=False, path_length=None), critical=True
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(
                    self.ca_key.public_key()
                ),
                critical=False,
            )
            .sign(self.ca_key, hashes.SHA256())
        )
        stem = f"{host}-{x509.random_serial_number()}"
        cert_path = self.root / f"{stem}.crt"
        key_path = self.root / f"{stem}.key"
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return cert_path, key_path

    def client_tls(self) -> ssl.SSLContext:
        """A client that trusts only this CA."""
        ctx = ssl.create_default_context(cafile=str(self.ca_file))
        ctx.set_alpn_protocols(["http/1.1"])
        return ctx


def relay_config(laptops: dict[str, Ed25519PrivateKey], pki: Pki) -> RelayConfig:
    """Loopback listeners on free ports."""
    cert, key = pki.issue(RELAY_NAME, ip="127.0.0.1")
    return RelayConfig(
        public_listen=("127.0.0.1", 0),
        tunnel_listen=("127.0.0.1", 0),
        tunnel_cert=cert,
        tunnel_key=key,
        laptops={
            name: Laptop(name, k.public_key(), wire.public_key_text(k.public_key()))
            for name, k in laptops.items()
        },
    )


def connector_tls(pki: Pki) -> ssl.SSLContext:
    """The connector's TLS to the relay, trusting the rig CA, checking the
    relay's own name."""
    ctx = ssl.create_default_context(cafile=str(pki.ca_file))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    return ctx


@dataclass
class Rig:
    """A running relay, stand-in core and (optionally) connector."""

    pki: Pki
    relay: Relay
    key: Ed25519PrivateKey
    core_port: int
    core_cert: tuple[Path, Path]
    seen: list[bytes] = field(default_factory=list)
    _tasks: list[asyncio.Task[None]] = field(default_factory=list)
    connectors: list[Connector] = field(default_factory=list)

    async def start_connector(
        self,
        key: Ed25519PrivateKey | None = None,
        *,
        name: str = NAME,
        target_port: int | None = None,
        max_streams: int = 256,
    ) -> Connector:
        """Run a connector (the real laptop's, or one with a stolen key) and
        wait until the relay accepted its control connection."""
        connector = Connector(
            ConnectorConfig(
                relay=("127.0.0.1", self.relay.tunnel_port),
                name=name,
                key=key or self.key,
                target=("127.0.0.1", target_port or self.core_port),
                max_streams=max_streams,
            ),
            connector_tls(self.pki),
        )
        self.connectors.append(connector)
        before = self.relay.registrations(name)
        task = asyncio.create_task(connector.run_once())
        self._tasks.append(task)
        connected = asyncio.create_task(connector.connected.wait())
        await asyncio.wait(
            {task, connected}, timeout=5, return_when=asyncio.FIRST_COMPLETED
        )
        connected.cancel()
        if task.done():
            task.result()  # raises the refusal
            raise ConnectionError("the control connection ended at once")
        # The relay registers the tunnel just after it says "ok".
        for _ in range(100):
            if self.relay.registrations(name) > before:
                return connector
            await asyncio.sleep(0.01)
        raise TimeoutError("the relay did not register the connector")

    async def request(
        self,
        path: str = "/",
        *,
        ctx: ssl.SSLContext | None = None,
        port: int = 0,
        source: str = "127.0.0.1",
    ) -> dict[str, str]:
        """One HTTPS request to the public name through the relay."""
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(
                "127.0.0.1",
                port or self.relay.public_port,
                ssl=ctx or self.pki.client_tls(),
                server_hostname=NAME,
                local_addr=(source, 0),
            ),
            5,
        )
        try:
            local = writer.get_extra_info("sockname")
            writer.write(f"GET {path} HTTP/1.1\r\nHost: {NAME}\r\n\r\n".encode())
            await writer.drain()
            data = await asyncio.wait_for(reader.read(), 5)
        finally:
            writer.close()
            with contextlib.suppress(OSError, ssl.SSLError):
                await writer.wait_closed()
        head, _, body = data.partition(b"\r\n\r\n")
        assert head.startswith(b"HTTP/1.1 200"), head
        value = json.loads(body)
        assert isinstance(value, dict)
        value["local"] = f"{local[0]}:{local[1]}"  # this client's own address
        return value

    async def stop(self) -> None:
        for connector in self.connectors:
            await connector.stop()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self.relay.close()


@contextlib.asynccontextmanager
async def running(
    *, extra_laptops: dict[str, Ed25519PrivateKey] | None = None, observe: bool = False
) -> AsyncIterator[Rig]:
    """A relay with one laptop (``NAME``) and its stand-in core, no connector yet."""
    with tempfile.TemporaryDirectory() as tmp:
        pki = Pki.make(Path(tmp))
        key = Ed25519PrivateKey.generate()
        seen: list[bytes] = []
        laptops = {NAME: key, **(extra_laptops or {})}
        relay = Relay(
            relay_config(laptops, pki), observe=seen.append if observe else None
        )
        await relay.start()
        core_cert = pki.issue(NAME)
        core = await standin.serve("127.0.0.1", 0, standin.tls_context(*core_cert))
        rig = Rig(
            pki=pki,
            relay=relay,
            key=key,
            core_port=int(core.sockets[0].getsockname()[1]),
            core_cert=core_cert,
            seen=seen,
        )
        try:
            yield rig
        finally:
            await rig.stop()
            core.close()
            await core.wait_closed()


async def hold_stream(
    rig: Rig, source: str = "127.0.0.1"
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """A TLS connection through the relay that sends nothing after the
    handshake, so its stream stays open."""
    return await asyncio.wait_for(
        asyncio.open_connection(
            "127.0.0.1",
            rig.relay.public_port,
            ssl=rig.pki.client_tls(),
            server_hostname=NAME,
            local_addr=(source, 0),
        ),
        5,
    )


async def manual_tunnel(
    rig: Rig,
    key: Ed25519PrivateKey,
    *,
    role: wire.Role = "control",
    name: str = NAME,
    stream: str = "",
    before_auth: Callable[[], None] | None = None,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, bool]:
    """A hand-driven tunnel connection; the last item says whether the relay
    answered "ok". ``before_auth`` runs between the challenge and the auth."""
    reader, writer = await asyncio.open_connection(
        "127.0.0.1",
        rig.relay.tunnel_port,
        ssl=connector_tls(rig.pki),
        server_hostname=RELAY_NAME,
    )
    await wire.write_frame(
        writer,
        {"t": "hello", "v": 1, "role": role, "name": name, "stream": stream},
    )
    nonce = bytes.fromhex((await wire.read_frame(reader))["nonce"])
    if before_auth is not None:
        before_auth()
    sig = wire.sign(key, role, name, stream, nonce)
    await wire.write_frame(writer, {"t": "auth", "sig": sig})
    try:
        ok = (await asyncio.wait_for(wire.read_frame(reader), 5))["t"] == "ok"
    except asyncio.IncompleteReadError:
        ok = False
    return reader, writer, ok
