"""The laptop host's Compose file keeps rule 13 and rule 8 (#136, #139).

Read as text (no YAML parser in the dev dependencies): the checks are on the
lines that matter, and a positive control proves each pattern matches.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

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
    # Built here from this repo (core, redactor, embedder); everything else pinned.
    local = ("${JARVIS_IMAGE", "${JARVIS_REDACTOR_IMAGE", "${JARVIS_EMBEDDER_IMAGE")
    external = [i for i in images if not i.startswith(local)]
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


def test_core_is_least_privilege() -> None:
    core = _service("core")
    assert 'JARVIS_REQUIRE_APP_ROLE: "true"' in core
    assert "migration_database_url" not in core  # only the migrate step holds it
    assert "migration_database_url" in _service("migrate")  # control


def test_the_trusted_proxy_is_the_tailnet_sidecar_and_nothing_else() -> None:
    """#201: the core believes X-Forwarded-For only from the sidecar's fixed
    address, and the sidecar proxies to the core's fixed address (by name it
    could reach the core over another network, as an untrusted peer)."""
    sidecar = re.search(
        r"^  tailscale:\n(?:    .*\n|\n)*?\s+tailnet:\n\s+ipv4_address: (\S+)",
        TEXT,
        re.MULTILINE,
    )
    core = re.search(
        r"^  core:\n(?:    .*\n|\n)*?\s+tailnet:\n\s+ipv4_address: (\S+)",
        TEXT,
        re.MULTILINE,
    )
    assert sidecar and core
    default = "${JARVIS_TAILNET_PREFIX:-172.30.47}"
    # Exactly the two sidecars (#233; Phase 10 adds the federation node, so
    # peers aren't all one rate-limit bucket): nothing else is trusted.
    trusted = re.search(
        r"JARVIS_TRUSTED_PROXIES: '\[\"([^\"]+)\", \"([^\"]+)\"\]'", TEXT
    )
    assert trusted, "exactly the two tailnet sidecars"
    assert trusted.group(1) == sidecar.group(1)
    fed = re.search(
        r"^  tailscale-fed:\n(?:    .*\n|\n)*?\s+tailnet:\n\s+ipv4_address: (\S+)",
        TEXT,
        re.MULTILINE,
    )
    assert fed and trusted.group(2) == fed.group(1)
    assert sidecar.group(1).startswith(default)  # the same overridable prefix
    assert "JARVIS_CLIENT_IP_SOURCE: proxy" in _service("core")
    serve = json.loads((COMPOSE.parent / "tailscale" / "serve.json").read_text())
    proxies = [
        handler["Proxy"]
        for site in serve["Web"].values()
        for handler in site["Handlers"].values()
    ]
    core_at = core.group(1).replace(default, "172.30.47")
    assert proxies == [f"http://{core_at}:8000"]
    assert serve["TCP"] == {"443": {"HTTPS": True}}  # HTTPS only, on the tailnet
    assert re.search(r"^  tailnet:\n    internal: true$", TEXT, re.MULTILINE), (
        "the sidecar-to-core network has no route out"
    )
    assert "TS_AUTHKEY" not in TEXT  # signed in once by the owner, no key stored
    assert "Funnel" not in json.dumps(serve) and "AllowFunnel" not in TEXT


CHECK = COMPOSE.parent / "tailscale" / "check-serve.sh"
SERVE = COMPOSE.parent / "tailscale" / "serve.json"


def _check(prefix: str, serve: Path) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": "/usr/bin:/bin",
        "JARVIS_TAILNET_PREFIX": prefix,
        "TS_SERVE_CONFIG": str(serve),
        "TS_CHECK_ONLY": "1",
    }
    return subprocess.run(  # noqa: S603 - a repo script, fixed arguments
        ["/bin/sh", str(CHECK)], env=env, capture_output=True, text=True, check=False
    )


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs a POSIX shell")
def test_the_sidecar_refuses_a_prefix_that_disagrees_with_serve_json(
    tmp_path: Path,
) -> None:
    """#233 re-review: JARVIS_TAILNET_PREFIX and serve.json must agree, or
    the core trusts one address while the sidecar proxies to another."""
    mismatch = _check("172.30.48", SERVE)
    assert mismatch.returncode == 1
    assert "refusing to start" in mismatch.stderr
    # Control: the shipped serve.json and the default prefix agree.
    match = _check("172.30.47", SERVE)
    assert match.returncode == 0, match.stderr
    # A reformatted file (other spacing) still matches; a dot isn't a wildcard.
    spaced = tmp_path / "serve.json"
    spaced.write_text(
        '{"Web":{"x:443":{"Handlers":{"/":{"Proxy" :"http://172.30.47.3:8000"}}}}}'
    )
    assert _check("172.30.47", spaced).returncode == 0
    lookalike = tmp_path / "lookalike.json"
    lookalike.write_text('{"Proxy": "http://172x30x47x3:8000"}')
    assert _check("172.30.47", lookalike).returncode == 1
    # Funnel (public exposure) and a second Proxy handler are refused.
    good = '"Proxy": "http://172.30.47.3:8000"'
    funnel = tmp_path / "funnel.json"
    funnel.write_text("{" + good + ', "AllowFunnel": {"x:443": true}}')
    assert "Funnel" in _check("172.30.47", funnel).stderr
    second = tmp_path / "second.json"
    second.write_text("{" + good + ', "Proxy": "http://203.0.113.9:80"}')
    assert "exactly one Proxy" in _check("172.30.47", second).stderr
    # A prefix that isn't three dotted numbers is refused before any regex.
    for bad in ("172.30.*", "172.30.47|1", "172.30", "a.b.c"):
        out = _check(bad, SERVE)
        assert out.returncode == 1 and "three dotted numbers" in out.stderr, bad
    # The compose file runs the check as the sidecar's entrypoint.
    assert 'entrypoint: ["/bin/sh", "/config/check-serve.sh"]' in _service("tailscale")


def test_the_redactor_sidecar_has_no_way_out_and_no_way_in() -> None:
    """#155, ADR 0033: no published port, only the internal "redact" network,
    a read-only file system and model mount, the token as a secret file."""
    redactor = _service("redactor")
    assert "ports:" not in redactor
    assert re.search(r"networks:\n      - redact\n", redactor)
    assert "egress" not in redactor and "backend" not in redactor
    assert re.search(r"^  redact:\n    internal: true$", TEXT, re.MULTILINE)
    assert "read_only: true" in redactor
    assert re.search(r"gliner-pii-edge:/model:ro\"", redactor)
    assert "REDACTOR_TOKEN_FILE: /run/secrets/redactor_token" in redactor
    core = _service("core")
    assert "JARVIS_REDACTOR_URL: http://redactor:8080" in core
    assert 'JARVIS_REQUIRE_REDACTOR: "true"' in core  # never silently off
    assert "JARVIS_REDACTOR_TOKEN_FILE: /run/secrets/redactor_token" in core
    assert "redact: {}" in core  # control: the core is on that network


def test_the_embedding_sidecar_has_no_way_out_and_no_way_in() -> None:
    """Phase 13.1b, ADR 0046: built like the redactor, on its own internal
    "embed" network shared only with the core."""
    embedder = _service("embedder")
    assert "ports:" not in embedder
    # Its only network: the list holds "embed" and nothing else.
    assert re.search(r"\n    networks:\n      - embed\n    healthcheck:", embedder)
    assert re.search(r"^  embed:\n    internal: true$", TEXT, re.MULTILINE)
    assert "read_only: true" in embedder
    assert re.search(r"/embedder:/models:ro\"", embedder)
    assert "EMBEDDER_TOKEN_FILE: /run/secrets/embedder_token" in embedder
    core = _service("core")
    assert "JARVIS_EMBEDDER_URL: http://embedder:8080" in core
    assert "JARVIS_EMBEDDER_TOKEN_FILE: /run/secrets/embedder_token" in core
    assert "embed: {}" in core  # control: the core is on that network
    # Only the core shares the network.
    services = TEXT.split("\nservices:\n", 1)[1].split("\nnetworks:\n", 1)[0]
    names = re.findall(r"^  ([a-z][\w-]*):$", services, re.M)
    assert "db" in names  # control: services are found
    on_embed = [n for n in names if re.search(r"- embed\n|\bembed: \{\}", _service(n))]
    assert sorted(on_embed) == ["core", "embedder"]


def test_the_core_gets_the_spend_caps_and_models() -> None:
    """#291: the owner's spend caps and per-role models reach the core from
    laptop.env; an unset one is passed empty, which keeps the default."""
    core = _service("core")
    names = {m.group("name") for m in ENV_LINE.finditer(core)}
    wanted = {
        "JARVIS_LLM_DAILY_BUDGET_USD",
        "JARVIS_LLM_MONTHLY_BUDGET_USD",
        "JARVIS_MODEL_ROUTER",
        "JARVIS_MODEL_CEO",
        "JARVIS_MODEL_DEPARTMENT",
        "JARVIS_MODEL_VERIFIER",
        "JARVIS_MODEL_VERIFIER_HIGH_STAKES",
        "JARVIS_MODEL_BOARD",
        "JARVIS_MODEL_MEMORY",
        "JARVIS_MEMORY_MONTHLY_BUDGET_USD",
    }
    assert wanted <= names, wanted - names
    for name in wanted:
        assert f"{name}: ${{{name}:-}}" in core, name
    # Every model role setting the core knows is passed (a new role is not
    # silently stuck on its default on the laptop).
    roles = {
        f"JARVIS_{f.upper()}" for f in Settings.model_fields if f.startswith("model_")
    }
    assert roles <= names, roles - names
    # Control: the pattern sees a variable.
    assert ENV_LINE.search("      JARVIS_X: ${JARVIS_X:-}\n")


@pytest.mark.parametrize(
    ("raw", "daily"),
    [("", "5"), ("  ", "5"), ("2.5", "2.5")],
)
def test_an_empty_cap_keeps_the_default(
    monkeypatch: pytest.MonkeyPatch, raw: str, daily: str
) -> None:
    """Compose passes an unset variable as empty: that must mean the default
    cap, never zero (calls blocked) or an error (core won't start)."""
    monkeypatch.setenv("JARVIS_LLM_DAILY_BUDGET_USD", raw)
    monkeypatch.setenv("JARVIS_LLM_MONTHLY_BUDGET_USD", "")
    settings = Settings()
    assert str(settings.llm_daily_budget_usd) == daily
    assert str(settings.llm_monthly_budget_usd) == "20"


CHECK_FED = COMPOSE.parent / "tailscale" / "check-serve-fed.sh"
SERVE_FED = COMPOSE.parent / "tailscale" / "serve-fed.json"


def _check_fed(prefix: str, serve: Path) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": "/usr/bin:/bin",
        "JARVIS_TAILNET_PREFIX": prefix,
        "TS_SERVE_CONFIG": str(serve),
        "TS_CHECK_ONLY": "1",
    }
    return subprocess.run(  # noqa: S603 - a repo script, fixed arguments
        ["/bin/sh", str(CHECK_FED)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_federation_node_serves_only_the_federation_paths(tmp_path: Path) -> None:
    """Phase 10 (ADR 0034, D1 (b)): the node shared with a peer reaches the
    inbox and the card only, never the app or /auth; it is off by default
    and has no published port. The core's only route to a tailnet peer is
    its proxy, at a fixed address on the internal network."""
    fed = _service("tailscale-fed")
    assert 'profiles: ["federation"]' in fed  # off unless enabled (D12)
    assert "ports:" not in fed and "TS_AUTHKEY" not in fed
    assert "ipv4_address: ${JARVIS_TAILNET_PREFIX:-172.30.47}.4" in fed
    assert 'entrypoint: ["/bin/sh", "/config/check-serve-fed.sh"]' in fed
    core = _service("core")
    assert (
        "JARVIS_FEDERATION_PROXY: http://${JARVIS_TAILNET_PREFIX:-172.30.47}.4:1055"
        in core
    )
    serve = json.loads(SERVE_FED.read_text())
    handlers = {p for site in serve["Web"].values() for p in site["Handlers"]}
    assert handlers == {
        "/federation/inbox",
        "/federation/pair",
        "/.well-known/agent-card.json",
    }
    assert _check_fed("172.30.47", SERVE_FED).returncode == 0  # control
    # A config that also serves the app, or proxies elsewhere, is refused.
    for bad in (
        serve
        | {
            "Web": {
                "x:443": {
                    "Handlers": {
                        **next(iter(serve["Web"].values()))["Handlers"],
                        "/": {"Proxy": "http://172.30.47.3:8000"},
                    }
                }
            }
        },
        json.loads(SERVE_FED.read_text().replace('/federation/inbox"', '/auth"', 1)),
        json.loads(SERVE_FED.read_text().replace("172.30.47.3", "172.30.47.9")),
        serve | {"AllowFunnel": {"x:443": True}},
    ):
        path = tmp_path / "serve.json"
        path.write_text(json.dumps(bad))
        result = _check_fed("172.30.47", path)
        assert result.returncode == 1, json.dumps(bad)
        assert "refusing to start" in result.stderr


def test_escaped_or_extra_entries_cant_slip_past_the_federation_check(
    tmp_path: Path,
) -> None:
    """Review of slice 2: a raw TCP forward, a JSON-escaped catch-all, a
    second host entry or a longer proxy target were let through by a
    grep-based check. Each must be refused."""
    text = SERVE_FED.read_text()
    tcp_forward = text.replace(
        '"443": { "HTTPS": true }',
        '"443": { "HTTPS": true }, "8443": { "TCPForward": "172.30.47.3:8000" }',
    )
    escaped = text.replace(
        '"/.well-known/agent-card.json"',
        r'"\/": { "Proxy": "http://172.30.47.3:8000" }, '
        '"/.well-known/agent-card.json"',
    )
    second_host = text.replace(
        '"Web": {',
        '"Web": { "${TS_CERT_DOMAIN}:8443": { "Handlers": { "/": '
        '{ "Proxy": "http://172.30.47.3:8000" } } },',
    )
    longer = text.replace("8000/federation/inbox", "8000/federation/inbox/x", 1)
    for bad in (tcp_forward, escaped, second_host, longer):
        assert bad != text
        path = tmp_path / "serve.json"
        path.write_text(bad)
        result = _check_fed("172.30.47", path)
        assert result.returncode == 1, bad
    # Control: the shipped file, reformatted, still passes.
    path = tmp_path / "serve.json"
    path.write_text(text.replace("\n", "\n\n").replace("  ", "\t"))
    assert _check_fed("172.30.47", path).returncode == 0


def test_the_core_gets_the_emergency_switches() -> None:
    """Owner decision 2026-12-06: calls off unless turned on; push cap."""
    core = _service("core")
    for name in ("JARVIS_EMERGENCY_CALLS_ENABLED", "JARVIS_EMERGENCY_PUSH_MAX_PER_DAY"):
        assert f"{name}: ${{{name}:-}}" in core, name


def test_empty_emergency_switches_keep_the_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JARVIS_EMERGENCY_CALLS_ENABLED", "")
    monkeypatch.setenv("JARVIS_EMERGENCY_PUSH_MAX_PER_DAY", "")
    settings = Settings()
    assert settings.emergency_calls_enabled is False
    assert settings.emergency_push_max_per_day == 24
    monkeypatch.setenv("JARVIS_EMERGENCY_CALLS_ENABLED", "true")  # control
    assert Settings().emergency_calls_enabled is True
