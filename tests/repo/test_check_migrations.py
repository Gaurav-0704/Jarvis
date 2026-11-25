"""The migration immutability check (infra/scripts/check_migrations.py)."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_migrations", ROOT / "infra/scripts/check_migrations.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cm = _module()


def test_new_migrations_are_fine() -> None:
    assert cm.changed({"0001.py": "a"}, {"0001.py": "a", "0002.py": "b"}) == []


def test_modified_or_removed_migrations_fail() -> None:
    base = {"0001.py": "a", "0002.py": "b"}
    assert cm.changed(base, {"0001.py": "x"}) == [
        "modified: 0001.py",
        "removed: 0002.py",
    ]


GIT = shutil.which("git")
needs_git = pytest.mark.skipif(GIT is None, reason="git not installed (CI has it)")


def _git(repo: Path, *args: str) -> str:
    assert GIT is not None
    return subprocess.run(  # noqa: S603 - fixed argv, no shell
        [GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway repo with one migration committed on a 'base' branch."""
    _git(tmp_path, "init", "-q", "-b", "base")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "user.name", "test")
    folder = tmp_path / cm.MIGRATIONS
    folder.mkdir(parents=True)
    (folder / "0001_base.py").write_text("one\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "checkout", "-q", "-b", "work")
    monkeypatch.chdir(tmp_path)
    return tmp_path


@needs_git
def test_end_to_end_against_a_real_repo(repo: Path) -> None:
    folder = repo / cm.MIGRATIONS
    (folder / "0002_new.py").write_text("two\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "add")
    assert cm.main(["base"]) == 0  # adding is fine (control)

    (folder / "0001_base.py").write_text("one, edited\n")
    _git(repo, "commit", "-q", "-am", "edit")
    assert cm.main(["base"]) == 1


@needs_git
def test_an_empty_base_fails_rather_than_passing_silently(repo: Path) -> None:
    # A branch whose commit has an empty tree, built with plumbing so the
    # working copy isn't touched.
    assert GIT is not None
    empty_tree = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [GIT, "-C", str(repo), "mktree"],
        input="",
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    commit = _git(repo, "commit-tree", empty_tree, "-m", "empty").strip()
    _git(repo, "branch", "empty", commit)
    assert cm.tree("empty") == {}  # control: the base really has no migrations
    assert cm.main(["empty"]) == 1


@needs_git
def test_the_real_branch_passes_against_main() -> None:
    """This branch adds migrations and changes none already on main."""
    try:
        _git(ROOT, "rev-parse", "--verify", "-q", "origin/main")
    except subprocess.CalledProcessError:
        pytest.skip("origin/main not fetched")
    base = cm.tree("origin/main")
    assert base, "control: main has migrations"
    assert cm.changed(base, cm.tree("HEAD")) == []
