"""Every model call goes through the gateway (ADR 0007).

Static checks over the repo:
* only ``jarvis_agents/anthropic_provider.py`` imports the ``anthropic`` SDK;
* nothing depends on or imports the Claude Agent SDK, LiteLLM or other
  model SDKs, which would bypass the gateway's DLP, budget and cost log;
* no code reads an ``ANTHROPIC_*`` variable except the adapter's guard.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "packages/agents/src/jarvis_agents/anthropic_provider.py"
CODE_DIRS = ["packages", "services", "evals", "infra/scripts"]
LOCKS = [
    *ROOT.glob("infra/requirements/*.txt"),
    *ROOT.glob("services/*/requirements.txt"),
    *ROOT.glob("packages/*/pyproject.toml"),
    *ROOT.glob("services/*/pyproject.toml"),
]
BANNED_DISTS = re.compile(r"(?im)^\s*\"?(claude[-_]agent[-_]sdk|litellm|openai)\b")
BANNED_IMPORTS = re.compile(
    r"^\s*(?:from|import)\s+(claude_agent_sdk|litellm|openai)\b", re.M
)
ANTHROPIC_IMPORT = re.compile(r"^\s*(?:from|import)\s+anthropic\b", re.M)
ENV_READ = re.compile(r"""["']ANTHROPIC_[A-Z_]*["']""")


def _python_files() -> list[Path]:
    files: list[Path] = []
    for d in CODE_DIRS:
        files += [
            p
            for p in (ROOT / d).rglob("*.py")
            if "node_modules" not in p.parts and ".venv" not in p.parts
        ]
    return files


def _source_files() -> list[Path]:
    return [p for p in _python_files() if "tests" not in p.parts]


def test_only_the_adapter_imports_the_anthropic_sdk() -> None:
    offenders = [
        p.relative_to(ROOT).as_posix()
        for p in _source_files()
        if p != ADAPTER and ANTHROPIC_IMPORT.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_no_gateway_bypassing_sdks_imported() -> None:
    offenders = [
        p.relative_to(ROOT).as_posix()
        for p in _python_files()
        if BANNED_IMPORTS.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_no_gateway_bypassing_sdks_declared_or_locked() -> None:
    offenders = [
        p.relative_to(ROOT).as_posix()
        for p in LOCKS
        if BANNED_DISTS.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_anthropic_env_is_read_only_by_the_guard() -> None:
    offenders = [
        p.relative_to(ROOT).as_posix()
        for p in _source_files()
        if p != ADAPTER and ENV_READ.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_adapter_is_the_only_anthropic_client_constructor() -> None:
    text = ADAPTER.read_text(encoding="utf-8")
    assert text.count("AsyncAnthropic(") == 1
    assert "base_url=API_BASE_URL" in text
    assert "api_key=api_key" in text
    assert "check_no_anthropic_env()" in text


def test_boundary_scans_can_see_offenders() -> None:
    """Positive control for the scans above: they see the source tree and
    locks, and their patterns match the one file allowed to offend."""
    files = _source_files()
    assert ADAPTER in files
    assert len(files) > 50
    assert LOCKS and all(p.exists() for p in LOCKS)
    adapter = ADAPTER.read_text(encoding="utf-8")
    assert ANTHROPIC_IMPORT.search(adapter)
    assert ENV_READ.search(adapter)
    assert BANNED_IMPORTS.search("import litellm\n")
    assert BANNED_IMPORTS.search("from claude_agent_sdk import query\n")
    assert BANNED_DISTS.search("litellm==1.80.0 \\\n")
