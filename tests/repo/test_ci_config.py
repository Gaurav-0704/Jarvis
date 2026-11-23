"""CI supply-chain checks: pinned actions, least privilege, locked deps (issue #3)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
REQUIREMENTS = sorted(
    [
        *(ROOT / "infra" / "requirements").glob("*.txt"),
        *ROOT.glob("services/*/requirements.txt"),
    ]
)

USES = re.compile(r"^\s*(?:-\s*)?uses:\s*(?P<ref>\S+)", re.MULTILINE)
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
REQ_LINE = re.compile(r"^[A-Za-z0-9_.-]+==[\w.]+(\s*;\s*.+?)?\s*\\$")
HASH_LINE = re.compile(r"^--hash=sha256:[0-9a-f]{64}(\s*\\)?$")


def test_workflows_exist() -> None:
    assert WORKFLOWS, "no workflows in .github/workflows"


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_actions_pinned_to_commit_sha(workflow: Path) -> None:
    refs = [m["ref"] for m in USES.finditer(workflow.read_text(encoding="utf-8"))]
    unpinned = [r for r in refs if not r.startswith("./") and not PINNED.match(r)]
    assert not unpinned, f"actions not pinned to a full SHA: {unpinned}"


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_workflow_permissions_read_only(workflow: Path) -> None:
    text = workflow.read_text(encoding="utf-8")
    assert re.search(r"^permissions:\s*\n\s+contents:\s*read\s*$", text, re.MULTILINE)
    assert "write" not in re.findall(r"^\s+\w[\w-]*:\s*(\w+)", text)


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_checkout_does_not_persist_credentials(workflow: Path) -> None:
    text = workflow.read_text(encoding="utf-8")
    checkouts = text.count("actions/checkout@")
    assert text.count("persist-credentials: false") == checkouts


def test_requirements_present() -> None:
    assert {p.name for p in REQUIREMENTS} >= {"dev.txt", "audit.txt"}


@pytest.mark.parametrize("req", REQUIREMENTS, ids=lambda p: p.name)
def test_requirements_fully_pinned(req: Path) -> None:
    """Every pin is ``==`` and carries at least one sha256 (#19)."""
    hashes_for_current: int | None = None
    for line in req.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("--hash"):
            assert HASH_LINE.match(line), f"{req.name}: bad hash line: {line}"
            assert hashes_for_current is not None, f"{req.name}: orphan hash"
            hashes_for_current += 1
            continue
        assert hashes_for_current != 0, f"{req.name}: pin without hashes"
        assert REQ_LINE.match(line), f"{req.name}: not pinned with ==: {line}"
        hashes_for_current = 0
    assert hashes_for_current, f"{req.name}: last pin without hashes"


@pytest.mark.parametrize(
    "path",
    [
        "infra/scripts/install-dev.sh",
        "services/core/Dockerfile",
        ".github/workflows/ci.yml",
    ],
)
def test_installs_require_hashes(path: str) -> None:
    text = (ROOT / path).read_text(encoding="utf-8")
    for line in text.splitlines():
        if "pip install" in line and " -r " in line:
            assert "--require-hashes" in line, f"{path}: {line.strip()}"
