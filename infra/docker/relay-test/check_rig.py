"""The client's checks against the running rig (#538). Exit 0 only if all pass.

1. Through the relay, HTTPS to the public name verifies against Pebble's root
   only (so the certificate came from ACME, by TLS-ALPN-01 through the relay),
   and the core reports this client's own address (PROXY v2).
2. A PROXY header the client sends itself is refused (forged address).
3. A connector with a key the relay doesn't hold is refused (stolen key
   replaced, or an attacker's own key).
4. The laptop has no reachable port.
"""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
import sys
import time
import urllib.request
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from jarvis_relay import proxy_v2, wire

RELAY = "172.30.53.10"
LAPTOP = "172.30.53.40"
ME = "172.30.53.30"
NAME = "jarvis.example.test"


def _pebble_root(shared: Path) -> str:
    """Pebble's per-run root, fetched over its API (which the rig CA signs)."""
    ctx = ssl.create_default_context(cafile=str(shared / "ca.pem"))
    with urllib.request.urlopen(
        "https://pebble:15000/roots/0", context=ctx, timeout=10
    ) as resp:
        return str(resp.read().decode("ascii"))


async def _get(ctx: ssl.SSLContext, prefix: bytes = b"") -> dict[str, str] | None:
    reader, writer = await asyncio.open_connection(RELAY, 443)
    writer.write(prefix)
    await writer.drain()
    try:
        await writer.start_tls(ctx, server_hostname=NAME)
        writer.write(f"GET /rig HTTP/1.1\r\nHost: {NAME}\r\n\r\n".encode())
        await writer.drain()
        data = await asyncio.wait_for(reader.read(), 10)
    except (ssl.SSLError, ConnectionError, OSError, asyncio.IncompleteReadError):
        return None
    finally:
        writer.close()
    value = json.loads(data.partition(b"\r\n\r\n")[2]) if data else None
    return value if isinstance(value, dict) else None


async def _intruder(shared: Path) -> bool:
    """Whether the relay accepts a control connection signed by a fresh key."""
    ctx = ssl.create_default_context(cafile=str(shared / "ca.pem"))
    reader, writer = await asyncio.open_connection(
        RELAY, 8443, ssl=ctx, server_hostname="relay.example.test"
    )
    try:
        await wire.write_frame(
            writer,
            {"t": "hello", "v": wire.VERSION, "role": "control", "name": NAME},
        )
        nonce = bytes.fromhex((await wire.read_frame(reader))["nonce"])
        sig = wire.sign(Ed25519PrivateKey.generate(), "control", NAME, "", nonce)
        await wire.write_frame(writer, {"t": "auth", "sig": sig})
        return (await wire.read_frame(reader)).get("t") == "ok"
    except asyncio.IncompleteReadError:
        return False
    finally:
        writer.close()


def _laptop_port_open(port: int) -> bool:
    try:
        with socket.create_connection((LAPTOP, port), timeout=2):
            return True
    except OSError:
        return False


async def main(shared: Path) -> int:
    """Run every check; print one line each."""
    ctx = ssl.create_default_context(cadata=_pebble_root(shared))
    answer = None
    deadline = time.monotonic() + 90
    while answer is None and time.monotonic() < deadline:
        answer = await _get(ctx)
        if answer is None:
            await asyncio.sleep(2)
    results = {
        "https through the relay with the ACME certificate": answer is not None,
        "core sees this client's address": answer is not None
        and str(answer.get("client", "")).startswith(f"{ME}:"),
        "client-sent PROXY header refused": await _get(
            ctx, proxy_v2.build(("203.0.113.66", 4444), (RELAY, 443))
        )
        is None,
        "connector with an unknown key refused": not await _intruder(shared),
        "laptop has no reachable port": not any(
            _laptop_port_open(p) for p in (443, 5001, 8443)
        ),
    }
    for check, ok in results.items():
        print(f"{'PASS' if ok else 'FAIL'}  {check}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(Path(sys.argv[1]))))
