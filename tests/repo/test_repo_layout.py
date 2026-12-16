"""Repo hygiene checks: layout, protected paths, and secret ignore rules (issue #2)."""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

LAYOUT_DIRS = [
    "apps/mobile",
    "services/core",
    "services/worker",
    "services/executor",
    "packages/agents",
    "packages/verify",
    "packages/guardian",
    "packages/federation",
    "evals",
    "infra",
]

# CLAUDE.md rule 11. Each must have an explicit CODEOWNERS entry.
PROTECTED_PATHS = [
    "/packages/guardian/",
    "/services/executor/",
    "**/approvals/",
    "**/permissions/",
    "/services/core/src/jarvis_core/memory/gate.py",
    "/.github/",
    "/CLAUDE.md",
]

SECRET_IGNORES = [".env", ".env.*", "*.pem", "*.key", "secrets/"]


def _codeowners_patterns() -> dict[str, list[str]]:
    """Return CODEOWNERS pattern -> owners, ignoring comments and blanks."""
    entries: dict[str, list[str]] = {}
    for line in (
        (ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8").splitlines()
    ):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        pattern, *owners = line.split()
        entries[pattern] = owners
    return entries


@pytest.mark.parametrize("rel", LAYOUT_DIRS)
def test_layout_dir_exists_with_readme(rel: str) -> None:
    path = ROOT / rel
    assert path.is_dir(), f"missing directory {rel}"
    assert (path / "README.md").is_file(), f"missing {rel}/README.md"


@pytest.mark.parametrize("pattern", PROTECTED_PATHS)
def test_protected_path_has_codeowner(pattern: str) -> None:
    entries = _codeowners_patterns()
    assert pattern in entries, f"CODEOWNERS has no entry for {pattern}"
    assert "@Gaurav-0704" in entries[pattern]


def test_codeowners_default_owner_is_first() -> None:
    # Later rules win in CODEOWNERS; `*` must come first so it can't
    # override protected paths.
    assert next(iter(_codeowners_patterns())) == "*"


@pytest.mark.parametrize("pattern", SECRET_IGNORES)
def test_gitignore_covers_secrets(pattern: str) -> None:
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert pattern in lines


def test_env_example_not_ignored() -> None:
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "!.env.example" in lines


@pytest.mark.parametrize(
    "name", [".editorconfig", "LICENSE", "SECURITY.md", "README.md"]
)
def test_root_hygiene_files_exist(name: str) -> None:
    assert (ROOT / name).is_file()
