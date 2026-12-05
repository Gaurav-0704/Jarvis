"""The laptop host's Compose file keeps rule 13 and rule 8 (#136, #139).

Read as text (no YAML parser in the dev dependencies): the checks are on the
lines that matter, and a positive control proves each pattern matches.
"""

from __future__ import annotations

import re
from pathlib import Path

from jarvis_core.secret_files import secret_field_names
from jarvis_core.settings import Settings

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "infra" / "laptop" / "compose.yaml"
TEXT = COMPOSE.read_text(encoding="utf-8")

PORT_LINE = re.compile(r'^\s+-\s+"(?P<spec>[^"]+:\d+)"\s*$', re.MULTILINE)
UNQUOTED_PORT = re.compile(r"^\s+-\s+[\d.]*:?\d+:\d+\s*$", re.MULTILINE)
ENV_LINE = re.compile(r"^\s+(?P<name>JARVIS_[A-Z0-9_]+):", re.MULTILINE)


def _service(name: str) -> str:
    """The block of one service (until the next top-level or service key)."""
    match = re.search(rf"^  {name}:\n(?P<body>(?:    .*\n|\n)*)", TEXT, re.MULTILINE)
    assert match, f"service {name} not found"
    return match.group("body")


def test_every_published_port_is_loopback() -> None:
    # Only the short, quoted form is allowed, so every publish is seen here.
    assert "published:" not in TEXT
    assert not UNQUOTED_PORT.findall(TEXT)
    assert UNQUOTED_PORT.search("    ports:\n      - 8000:8000\n")  # control
    specs = [m.group("spec") for m in PORT_LINE.finditer(TEXT)]
    assert specs, "control: the core publishes one port"
    assert all(spec.startswith("127.0.0.1:") for spec in specs), specs
    # Control: the pattern would catch an all-interfaces publish.
    assert PORT_LINE.search('    ports:\n      - "8000:8000"\n')


def test_no_service_shares_the_host_network() -> None:
    # network_mode: host would bypass every port binding above (rule 13).
    pattern = re.compile(r"^\s+network_mode:", re.MULTILINE)
    assert not pattern.search(TEXT)
    assert pattern.search("  core:\n    network_mode: host\n")  # control


def test_long_form_ports_are_refused() -> None:
    # Long form (target/published/host_ip) is not allowed at all, so the
    # quoted short form above is the only way to publish, and it is checked.
    for key in ("published:", "host_ip:", "target:"):
        assert key not in TEXT, key


def test_database_is_unpublished_and_on_an_internal_network() -> None:
    db = _service("db")
    assert "ports:" not in db
    assert "networks:\n      - backend" in db
    assert re.search(r"^  backend:\n    internal: true$", TEXT, re.MULTILINE)


def test_images_are_pinned_by_digest() -> None:
    images = re.findall(r"^\s+image:\s+(\S+)", TEXT, re.MULTILINE)
    external = [i for i in images if not i.startswith("${JARVIS_IMAGE")]
    assert external, "control: the database image is listed"
    assert all("@sha256:" in i for i in external), external


def test_no_secret_is_set_inline() -> None:
    secrets = {f"JARVIS_{name.upper()}" for name in secret_field_names(Settings)}
    assert "JARVIS_ANTHROPIC_API_KEY" in secrets  # control: the list is real
    named = [m.group("name") for m in ENV_LINE.finditer(TEXT)]
    inline = [n for n in named if n in secrets]
    assert not inline, f"set as files (JARVIS_<NAME>_FILE) instead: {inline}"
    assert "JARVIS_ENCRYPTION_KEYS_FILE" in named  # control: files are used
    assert "POSTGRES_PASSWORD:" not in TEXT


def test_core_is_least_privilege_and_keys_rate_limits_on_the_peer() -> None:
    core = _service("core")
    assert 'JARVIS_REQUIRE_APP_ROLE: "true"' in core
    assert "JARVIS_CLIENT_IP_SOURCE: peer" in core
    assert "migration_database_url" not in core  # only the migrate step holds it
    assert "migration_database_url" in _service("migrate")  # control
