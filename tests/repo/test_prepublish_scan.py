"""The pre-publication scanner (Phase 11 slice 3, #276): finds planted
paths and personal data in any ref, prints no value, and honours the local
allowlist."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

# Values built here, never written in this file as literals that look real.
EMAIL = "jane.doe" + "@" + "mailbox.org"
PHONE = "+44" + "2071234567"
HOME = "C:\\Users\\" + "janedoe" + "\\notes"
TAILNET = "laptop." + "tailabcd" + ".ts.net"
RAILWAY = "my-app-x1" + ".up.railway.app"
OWN = "Jane Q Doe"


@pytest.fixture(scope="module")
def scan() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "prepublish_scan", ROOT / "infra/scripts/prepublish_scan.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses look their module up here
    spec.loader.exec_module(mod)
    return mod


def _git(repo: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603 - fixed argv
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.name", "T")
    _git(r, "config", "user.email", "t@users.noreply.github.com")
    (r / "pkg").mkdir()
    (r / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (r / "safe.md").write_text(
        "contact someone@example.com, +15550100000, C:\\Users\\<you>\\x, "
        "jarvis.tail1234.ts.net\n",
        encoding="utf-8",
    )
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "safe")
    # Only on a side branch: still a ref, still scanned.
    _git(r, "checkout", "-q", "-b", "side")
    (r / "_import").mkdir()
    (r / "_import" / "notes.md").write_text(
        f"{EMAIL} {PHONE} {HOME} {TAILNET} {RAILWAY} {OWN}\n", encoding="utf-8"
    )
    # An empty .env shares its blob with the empty __init__.py on main.
    (r / ".env").write_text("", encoding="utf-8")
    # UTF-16 text (PowerShell's `>`), and a binary file.
    (r / "dump.txt").write_bytes(("contact " + EMAIL).encode("utf-16"))
    (r / "logo.png").write_bytes(bytes([0x89]) + b"PNG" + bytes(2) + b"binary")
    _git(r, "add", "-A")
    _git(r, "-c", "user.email=" + EMAIL, "commit", "-qm", "oops")
    # A value only in a commit message.
    _git(r, "commit", "-q", "--allow-empty", "-m", "call me on 415-867-5309")
    _git(r, "checkout", "-q", "main")
    return r


def test_finds_every_planted_kind_in_any_ref(scan: ModuleType, repo: Path) -> None:
    found, stats = scan.scan_repo(repo, [OWN])
    rules = {f.rule for f in found}
    assert rules == {
        "path",
        "email",
        "phone",
        "home-path",
        "tailnet",
        "railway-host",
        "personal",
        "skipped-binary",
    }, rules
    paths = {f.path for f in found if f.rule == "path"}
    # The empty .env is found although its blob is also an empty __init__.py.
    assert paths == {"_import/notes.md", ".env"}, paths
    # The UTF-16 file is read as text; the binary is listed, not scanned.
    assert ("email", "dump.txt") in {(f.rule, f.path) for f in found}
    assert ("skipped-binary", "logo.png") in {(f.rule, f.path) for f in found}
    # A value only in a commit message.
    meta = {f.rule for f in found if f.path.startswith("(commit")}
    assert "phone" in meta
    # The documented placeholders on main are not findings (control).
    assert not [f for f in found if f.path == "safe.md"]
    # The side commit's author and committer fields.
    assert stats["commit emails: other (public with the history, D11)"] == 2
    assert stats["commit emails: GitHub no-reply"] >= 1


def test_prints_no_value_and_allowlists_by_digest(
    scan: ModuleType, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    personal = tmp_path / "personal.txt"
    personal.write_text(f"# mine\n{OWN}\n", encoding="utf-8")
    none = tmp_path / "none.txt"
    assert (
        scan.main([str(repo), "--personal", str(personal), "--allow", str(none)]) == 1
    )
    out = capsys.readouterr().out
    for value in (EMAIL, PHONE, "janedoe", TAILNET, RAILWAY, OWN):
        assert value not in out, value
    assert "_import/notes.md" in out  # paths are shown
    # Allowlisting every finding makes it pass.
    found, _ = scan.scan_repo(repo, [OWN])
    allow = tmp_path / "allow.txt"
    allow.write_text("\n".join(f.key() for f in found), encoding="utf-8")
    assert (
        scan.main([str(repo), "--personal", str(personal), "--allow", str(allow)]) == 0
    )


def test_paths_only_checks_paths(scan: ModuleType, repo: Path, tmp_path: Path) -> None:
    found, stats = scan.scan_repo(repo, [OWN], paths_only=True)
    assert {f.rule for f in found} == {"path"}
    assert stats["blobs checked (paths only)"] >= 2
    none = tmp_path / "none.txt"
    assert scan.main([str(repo), "--paths-only", "--allow", str(none)]) == 1


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("a@shop.example", None),
        ("a@x.invalid", None),
        ("bot@users.noreply.github.com", None),
        ("+15550101234", None),
        ("/home/runner/work", None),
        ("jarvis.tail0000.ts.net", None),
        ("someone@gmail.com", "email"),
        ("+919876543210", "phone"),
        ("/Users/alice/x", "home-path"),
        ("pc.tail9z9z.ts.net", "tailnet"),
        ("+91 98765 43210", "phone"),
        ("+1 (415) 867-5309", "phone"),
        ("415-867-5309", "phone"),
        ("(415) 555-0123", None),  # the 555 test range
        ("2026-12-06", None),  # a date, not a phone number
        ("c:\\users\\alice\\x", "home-path"),
        ("\\\\wsl$\\Ubuntu\\home\\alice", "home-path"),
    ],
)
def test_rules(scan: ModuleType, text: str, rule: str | None) -> None:
    found = scan.scan_text("f", "b" * 40, text, [])
    assert [f.rule for f in found] == ([rule] if rule else [])
