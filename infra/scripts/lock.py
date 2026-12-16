"""Regenerate fully pinned requirement locks.

Usage (from repo root, with any Python 3.13):
    python infra/scripts/lock.py

Each lock is built in a fresh temporary venv from its pinned top-level inputs,
then frozen (top-level + transitive). Local jarvis-* packages are excluded.
The current lock is used as a constraint, so re-locking keeps existing
transitive pins unless a new input needs a change.

Every pin carries the sha256 of every file PyPI has for that version (#19),
so installs run with --require-hashes and a swapped file is refused.
"""

from __future__ import annotations

import json
import subprocess  # fixed argv, no shell
import sys
import tempfile
import urllib.request
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

DEV_TOOLS = ["ruff==0.17.6", "mypy==2.4.1", "pytest==9.2.0", "httpx2==2.17.1"]
AUDIT_TOOLS = ["pip-audit==2.10.1"]

LOCKS: dict[Path, tuple[str, list[str]]] = {
    ROOT / "infra/requirements/dev.txt": (
        "Dev tools: lint, type check, tests.",
        DEV_TOOLS,
    ),
    ROOT / "infra/requirements/audit.txt": (
        "Dependency audit tool, kept apart from dev.txt.",
        AUDIT_TOOLS,
    ),
    ROOT / "infra/requirements/build.txt": (
        "Build backend for first-party packages (installed before them, then "
        "they are built with --no-build-isolation so nothing unpinned resolves).",
        ["hatchling==1.33.0", "editables==0.6"],
    ),
    ROOT / "services/redactor/requirements.txt": (
        "Runtime lock for services/redactor (the local redaction model sidecar, #155).",
        ["./services/redactor"],
    ),
    ROOT / "services/embedder/requirements.txt": (
        "Runtime lock for services/embedder (the local embedding model sidecar, #656).",
        ["./services/embedder"],
    ),
    ROOT / "services/relay/requirements.txt": (
        "Runtime lock for services/relay and the laptop connector in services/worker "
        "(ADR 0030 Design A, #538).",
        ["./services/relay", "./services/worker"],
    ),
    ROOT / "services/core/requirements.txt": (
        "Runtime lock for services/core (includes packages/guardian and agents deps).",
        [
            "./packages/guardian",
            "./packages/agents",
            "./packages/verify",
            "./packages/federation",
            "./services/core",
        ],
    ),
}

# Locks installed side by side in the dev venv must agree on shared packages:
# the redactor lock is resolved within the core and dev pins (#155).
CONSTRAINED_BY: dict[Path, list[Path]] = {
    ROOT / "services/relay/requirements.txt": [
        ROOT / "services/core/requirements.txt",
        ROOT / "infra/requirements/dev.txt",
        ROOT / "infra/requirements/audit.txt",
        ROOT / "infra/requirements/build.txt",
    ],
    # The same runtime as the redactor: one version of each package.
    ROOT / "services/embedder/requirements.txt": [
        ROOT / "services/redactor/requirements.txt",
        ROOT / "services/core/requirements.txt",
        ROOT / "infra/requirements/dev.txt",
        ROOT / "infra/requirements/audit.txt",
        ROOT / "infra/requirements/build.txt",
    ],
    ROOT / "services/redactor/requirements.txt": [
        ROOT / "services/core/requirements.txt",
        ROOT / "infra/requirements/dev.txt",
        ROOT / "infra/requirements/audit.txt",
        ROOT / "infra/requirements/build.txt",
    ],
}


def _name(pin: str) -> str:
    """The normalised package name of ``name==version``."""
    return pin.split("==", 1)[0].strip().lower().replace("_", "-")


WIN_ONLY = {"colorama"}


def _pins(path: Path) -> list[str]:
    """``name==version`` lines (markers kept, hashes dropped) of an existing lock."""
    if not path.exists():
        return []
    pins = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip().removesuffix("\\").strip()
        if line and not line.startswith(("#", "--hash")):
            pins.append(line)
    return pins


def _hashes(pin: str) -> list[str]:
    """sha256 of every distribution file PyPI lists for ``name==version``."""
    name, _, version = pin.split(";")[0].strip().partition("==")
    url = f"https://pypi.org/pypi/{name}/{version}/json"
    with urllib.request.urlopen(url, timeout=60) as resp:
        data = json.load(resp)
    digests = sorted({f["digests"]["sha256"] for f in data["urls"]})
    if not digests:
        msg = f"no files on PyPI for {pin}"
        raise RuntimeError(msg)
    return digests


def _with_hashes(pins: list[str]) -> list[str]:
    out = []
    for pin in pins:
        out.append(pin + " \\")
        digests = _hashes(pin)
        for i, digest in enumerate(digests):
            tail = "" if i == len(digests) - 1 else " \\"
            out.append(f"    --hash=sha256:{digest}{tail}")
    return out


def _freeze(inputs: list[str], constraints: list[str]) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        venv.create(tmp, with_pip=True)
        cfile = Path(tmp) / "constraints.txt"
        cfile.write_text("\n".join(constraints) + "\n", encoding="utf-8")
        bindir = "Scripts" if sys.platform == "win32" else "bin"
        py = str(Path(tmp) / bindir / "python")
        subprocess.run(  # noqa: S603
            [
                py,
                "-m",
                "pip",
                "install",
                "-q",
                "--no-input",
                "--disable-pip-version-check",
                "-c",
                str(cfile),
                *inputs,
            ],
            check=True,
            cwd=ROOT,
        )
        out = subprocess.run(  # noqa: S603
            [py, "-m", "pip", "freeze", "--exclude-editable"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    lines = []
    for line in out.splitlines():
        name = line.split("==")[0].lower()
        if name.startswith("jarvis") or " @ " in line:
            continue
        if name in WIN_ONLY:
            line += ' ; sys_platform == "win32"'
        lines.append(line)
    return lines


def main() -> None:
    """Write every lock file."""
    for path, (title, inputs) in LOCKS.items():
        existing = [
            p
            for p in inputs
            if not p.startswith("./") or (ROOT / p / "pyproject.toml").exists()
        ]
        # The other files' pins win over this file's old ones, package by
        # package: CI installs every lock together (pip-audit), so a shared
        # package must have one version everywhere.
        by_name = {_name(p): p for p in _pins(path)}
        for other in CONSTRAINED_BY.get(path, []):
            by_name.update({_name(p): p for p in _pins(other)})
        constraints = list(by_name.values())
        lines = _with_hashes(_freeze(existing, constraints))
        header = [
            f"# {title}",
            "# Generated by infra/scripts/lock.py (Python 3.13). Do not edit by hand.",
        ]
        path.write_text(
            "\n".join([*header, *lines]) + "\n", encoding="utf-8", newline="\n"
        )
        pins = sum(1 for line in lines if not line.startswith(" "))
        print(f"wrote {path.relative_to(ROOT)} ({pins} pins, hashed)")


if __name__ == "__main__":
    main()
