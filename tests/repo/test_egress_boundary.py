"""Every outbound HTTP client is built by the egress allowlist (#69, ADR 0020).

Static checks over the shipped code: no module other than
``jarvis_guardian/egress.py`` constructs an HTTP client, transport, connection
pool, opener or raw socket connection, and the model provider adapter gets
its client from the egress factory. With ``test_no_fetch`` (which limits who
may even import a network library) this makes the factory the one choke
point.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EGRESS = ROOT / "packages/guardian/src/jarvis_guardian/egress.py"
ADAPTER = ROOT / "packages/agents/src/jarvis_agents/anthropic_provider.py"
# Reviewed exceptions. The self-audit probes the operator's *own* server,
# which may be localhost or a private address that the egress address rules
# refuse by design; it sends no token and follows no redirect (ADR 0035).
# Bringing it under an egress purpose is #185.
# The redactor client talks only to the local redaction sidecar on the
# internal Docker network (a private address the egress rules also refuse):
# one configured http://name:port, the token, no redirects, no proxy, and
# that network has no route out (#155, ADR 0033).
EXCEPTIONS = {
    ROOT / "services/core/src/jarvis_core/selfaudit/probe.py",
    ROOT / "services/core/src/jarvis_core/llm/redactor_client.py",
}
CONSTRUCTS_CLIENT = re.compile(
    r"\b(?:httpx2?|httpcore2?)\.(?:Client|AsyncClient|HTTPTransport|AsyncHTTPTransport"
    r"|ConnectionPool|AsyncConnectionPool|HTTPProxy|SyncBackend|AnyIOBackend)\s*\("
    r"|\b(?:build_opener|urlopen|HTTPSConnection|HTTPConnection|create_connection)\s*\("
    r"|\b(?:AsyncAnthropic|Anthropic)\([^)]*\)"
    r"|\bsocket\.socket\s*\("
)


def _sources() -> list[Path]:
    return [
        p
        for d in ("packages", "services")
        for p in (ROOT / d).rglob("*.py")
        if "tests" not in p.parts and ".venv" not in p.parts
    ]


def test_only_the_egress_module_builds_http_clients() -> None:
    offenders = []
    for path in _sources():
        if path == EGRESS or path in EXCEPTIONS:
            continue
        text = path.read_text(encoding="utf-8")
        for m in CONSTRUCTS_CLIENT.finditer(text):
            if path == ADAPTER and m.group(0).startswith("AsyncAnthropic("):
                continue  # the SDK object itself; its HTTP client is checked below
            offenders.append(f"{path.relative_to(ROOT).as_posix()}: {m.group(0)}")
    assert offenders == []


def test_the_model_adapter_uses_an_egress_client() -> None:
    text = ADAPTER.read_text(encoding="utf-8")
    assert "egress.async_client(" in text
    assert "egress.Purpose.MODEL" in text


def test_the_egress_module_disables_env_proxies_and_redirects() -> None:
    text = EGRESS.read_text(encoding="utf-8")
    assert text.count("trust_env=False") >= 4  # transports and clients
    assert text.count("follow_redirects=False") == 2


def test_the_scan_sees_offenders() -> None:
    """Positive control for the pattern and the file list."""
    for sample in (
        "c = httpx2.Client(timeout=5)",
        "t = httpx2.HTTPTransport()",
        "pool = httpcore2.ConnectionPool(network_backend=b)",
        "opener = urllib.request.build_opener()",
        "urlopen(url)",
        "conn = http.client.HTTPSConnection(host)",
        "s = socket.socket()",
        "anthropic.AsyncAnthropic(api_key=k)",
    ):
        assert CONSTRUCTS_CLIENT.search(sample), sample
    assert EGRESS in _sources() and len(_sources()) > 50
    assert CONSTRUCTS_CLIENT.search(EGRESS.read_text(encoding="utf-8"))
