"""The relay's configuration: one TOML file on the VPS, no admin API.

```toml
[relay]
public_listen = "[::]:443"          # where clients connect (TLS passes through)
tunnel_listen = "[::]:8443"         # where laptop connectors dial in
tunnel_cert = "/etc/jarvis-relay/tunnel.crt"  # the relay's OWN name, not a laptop's
tunnel_key = "/etc/jarvis-relay/tunnel.key"
max_streams_per_laptop = 256

[[laptop]]
name = "jarvis.example.org"         # the laptop's public host name (SNI)
public_key = "<base64url Ed25519 public key from `python -m jarvis_worker keygen`>"
```

Replacing a laptop's ``public_key`` and reloading (SIGHUP) cuts off a stolen
connector key at once (ADR 0030 point 5).
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from jarvis_relay import clienthello
from jarvis_relay.wire import load_public_key, public_key_text


class ConfigError(ValueError):
    """The relay's config file is wrong; the relay doesn't start."""


@dataclass(frozen=True)
class Laptop:
    """One laptop that may register a public name."""

    name: str
    public_key: Ed25519PublicKey = field(compare=False)
    key_text: str


@dataclass(frozen=True)
class RelayConfig:
    """Everything the relay reads at start and on reload."""

    public_listen: tuple[str, int]
    tunnel_listen: tuple[str, int]
    tunnel_cert: Path
    tunnel_key: Path
    laptops: dict[str, Laptop]
    max_streams_per_laptop: int = 256


def parse_listen(text: str) -> tuple[str, int]:
    """``host:port`` or ``[v6]:port``."""
    host, sep, port = text.rpartition(":")
    if not sep or not port.isdigit() or not 0 < int(port) < 65536:
        raise ConfigError(f"listen address {text!r} needs host:port")
    return host.strip("[]"), int(port)


def load(path: Path) -> RelayConfig:
    """Read and check the config file."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    return from_dict(data, base=path.parent)


def from_dict(data: Mapping[str, object], *, base: Path) -> RelayConfig:
    """Build and check a config from parsed TOML."""
    relay = data.get("relay")
    if not isinstance(relay, dict):
        raise ConfigError("missing [relay]")
    laptops: dict[str, Laptop] = {}
    entries = data.get("laptop", [])
    if not isinstance(entries, list):
        raise ConfigError("[[laptop]] must be a list")
    for entry in entries:
        if not isinstance(entry, dict):
            raise ConfigError("[[laptop]] entries are tables")
        name = str(entry.get("name", "")).lower()
        if not clienthello.is_host_name(name):
            raise ConfigError(f"laptop name {name!r} is not a host name")
        if name in laptops:
            raise ConfigError(f"laptop name {name!r} is listed twice")
        try:
            key = load_public_key(str(entry.get("public_key", "")))
        except ValueError as exc:
            raise ConfigError(f"laptop {name!r}: bad public_key") from exc
        laptops[name] = Laptop(name, key, public_key_text(key))
    max_streams = relay.get("max_streams_per_laptop", 256)
    if not isinstance(max_streams, int) or not 0 < max_streams <= 4096:
        raise ConfigError("max_streams_per_laptop must be 1-4096")
    return RelayConfig(
        public_listen=parse_listen(str(relay.get("public_listen", ""))),
        tunnel_listen=parse_listen(str(relay.get("tunnel_listen", ""))),
        tunnel_cert=base / str(relay.get("tunnel_cert", "")),
        tunnel_key=base / str(relay.get("tunnel_key", "")),
        laptops=laptops,
        max_streams_per_laptop=max_streams,
    )
