"""infra/laptop/backup-cycle.sh (#150, ADR 0037), with a fake backup step.

The real backup.sh needs Docker and age; it is covered end to end by
infra/laptop/test-laptop-stack.sh (#148). Here the cycle's own logic is
checked: the status file, retention, the off-site copy and its checksum
check, and failures. Every refusal has a control.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CYCLE = ROOT / "infra" / "laptop" / "backup-cycle.sh"
NOW = datetime(2026, 12, 6, 3, 0, tzinfo=UTC)

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("sha256sum") is None,
    reason="needs bash and coreutils (Linux CI, the dev container)",
)


def _stamp(at: datetime) -> str:
    return at.strftime("%Y%m%dT%H%M%SZ")


def _fake_backup(tmp: Path, mode: str = "ok") -> str:
    """A stand-in for backup.sh: writes one backup at NOW (or fails)."""
    script = tmp / "fake-backup.sh"
    stamp = _stamp(NOW)
    body = {
        "ok": f"""
cd "$JARVIS_BACKUP_DIR"
printf 'dump' > jarvis-{stamp}.dump.age
printf 'cps' > jarvis-{stamp}.checkpoints.age
sha256sum jarvis-{stamp}.dump.age jarvis-{stamp}.checkpoints.age > jarvis-{stamp}.sha256
""",
        "fail": "echo 'pg_dump: could not connect to /secret/path' >&2; exit 1",
        "incomplete": f'cd "$JARVIS_BACKUP_DIR"; printf d > jarvis-{stamp}.dump.age',
        "tampered": f"""
cd "$JARVIS_BACKUP_DIR"
printf 'dump' > jarvis-{stamp}.dump.age
printf 'cps' > jarvis-{stamp}.checkpoints.age
sha256sum jarvis-{stamp}.dump.age jarvis-{stamp}.checkpoints.age > jarvis-{stamp}.sha256
printf 'changed' > jarvis-{stamp}.dump.age
""",
    }[mode]
    script.write_text("#!/usr/bin/env bash\nset -e\n" + body, encoding="utf-8")
    return str(script)


def _old_backup(directory: Path, at: datetime) -> str:
    stamp = _stamp(at)
    for ext in ("dump.age", "checkpoints.age"):
        (directory / f"jarvis-{stamp}.{ext}").write_text("old", encoding="utf-8")
    subprocess.run(  # noqa: S603 - fixed arguments, test data
        [  # noqa: S607 - coreutils on PATH, as the script uses
            "sha256sum",
            f"jarvis-{stamp}.dump.age",
            f"jarvis-{stamp}.checkpoints.age",
        ],
        cwd=directory,
        stdout=(directory / f"jarvis-{stamp}.sha256").open("w"),
        check=True,
    )
    return stamp


def _run(
    tmp: Path, mode: str = "ok", offsite: Path | None = None, keep: int | str = 7
) -> tuple[int, dict[str, object]]:
    backups = tmp / "backups"
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp),
        "JARVIS_ENV_FILE": str(tmp / "none.env"),
        "JARVIS_BACKUP_DIR": str(backups),
        "JARVIS_BACKUP_KEEP_DAYS": str(keep),
        "JARVIS_BACKUP_TEST_SCRIPT": _fake_backup(tmp, mode),
        "JARVIS_BACKUP_LOG": str(tmp / "wsl" / "backup-cycle.log"),
        "JARVIS_BACKUP_NOW": str(int(NOW.timestamp())),
    }
    if offsite is not None:
        env["JARVIS_BACKUP_OFFSITE_DIR"] = str(offsite)
    done = subprocess.run(  # noqa: S603 - the repo's own script
        ["bash", str(CYCLE)],  # noqa: S607 - bash on PATH, as the task runs it
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    status = json.loads((backups / "status.json").read_text(encoding="utf-8"))
    return done.returncode, status


def test_a_good_cycle_writes_the_status(tmp_path: Path) -> None:
    code, status = _run(tmp_path)
    assert code == 0
    assert status == {
        "version": 1,
        "last_attempt": "2026-12-06T03:00:00Z",
        "ok": True,
        "error": None,
        "last_success": "2026-12-06T03:00:00Z",
        "offsite": "off",
        "last_offsite_success": None,
        "keep_days": 7,
        "backups_kept": 1,
    }


def test_nothing_leaves_without_an_offsite_folder(tmp_path: Path) -> None:
    _run(tmp_path)
    copies = [p for p in tmp_path.rglob("jarvis-*") if "backups" not in p.parts]
    assert copies == []


def test_retention_deletes_old_backups_but_keeps_the_newest(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    old = _old_backup(backups, NOW - timedelta(days=10))
    recent = _old_backup(backups, NOW - timedelta(days=3))
    _run(tmp_path)
    names = {p.name for p in backups.iterdir()}
    assert not any(old in n for n in names)
    assert f"jarvis-{recent}.dump.age" in names  # control: within 7 days


def test_a_failed_backup_keeps_the_older_ones(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    old = _old_backup(backups, NOW - timedelta(days=10))
    _run(tmp_path, "fail")
    # Pruning happens only after a good backup: never down to nothing.
    assert (backups / f"jarvis-{old}.dump.age").exists()


def test_offsite_copy_is_made_and_verified(tmp_path: Path) -> None:
    offsite = tmp_path / "offsite"
    code, status = _run(tmp_path, offsite=offsite)
    assert code == 0
    assert status["offsite"] == "ok"
    assert status["last_offsite_success"] == "2026-12-06T03:00:00Z"
    stamp = _stamp(NOW)
    assert {p.name for p in offsite.iterdir()} == {
        f"jarvis-{stamp}.dump.age",
        f"jarvis-{stamp}.checkpoints.age",
        f"jarvis-{stamp}.sha256",
    }
    # No path is ever written to the status file.
    raw = (tmp_path / "backups" / "status.json").read_text(encoding="utf-8")
    assert str(tmp_path) not in raw


def test_an_unreachable_offsite_folder_fails_the_cycle(tmp_path: Path) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where the folder should be", encoding="utf-8")
    code, status = _run(tmp_path, offsite=blocked)
    assert code == 1
    assert status["ok"] is True and status["offsite"] == "failed"
    # Control: a reachable folder works (above).


@pytest.mark.parametrize(
    ("mode", "error"),
    [
        ("fail", "backup_failed"),
        ("incomplete", "backup_incomplete"),
        ("tampered", "backup_incomplete"),
    ],
)
def test_failures_are_fixed_codes_without_details(
    tmp_path: Path, mode: str, error: str
) -> None:
    code, status = _run(tmp_path, mode, offsite=tmp_path / "offsite")
    assert code == 1
    assert status["ok"] is False and status["error"] == error
    assert status["last_success"] is None
    assert status["offsite"] == "off"  # nothing copied after a failure
    raw = (tmp_path / "backups" / "status.json").read_text(encoding="utf-8")
    assert "secret" not in raw and "pg_dump" not in raw


def test_a_failure_keeps_the_last_success_time(tmp_path: Path) -> None:
    _run(tmp_path)
    for p in (tmp_path / "backups").glob("jarvis-*"):
        p.unlink()
    code, status = _run(tmp_path, "fail")
    assert code == 1
    assert status["last_success"] == "2026-12-06T03:00:00Z"


def test_leading_zero_days_are_decimal(tmp_path: Path) -> None:
    """'08' is eight days (bash would read it as invalid octal and abort)."""
    code, status = _run(tmp_path, keep="08")
    assert code == 0
    assert status["keep_days"] == 8


def test_the_log_stays_out_of_the_backup_folder(tmp_path: Path) -> None:
    """The backup folder may be synced (Documents to OneDrive); the log may
    name paths, so it lives inside WSL instead."""
    _run(tmp_path, "fail")
    backups = tmp_path / "backups"
    assert not [p for p in backups.iterdir() if p.name.endswith(".log")]
    assert (tmp_path / "wsl" / "backup-cycle.log").exists()


def test_a_second_cycle_at_the_same_time_is_refused(tmp_path: Path) -> None:
    import fcntl

    lock = tmp_path / "wsl" / "backup-cycle.lock"
    lock.parent.mkdir(parents=True)
    backups = tmp_path / "backups"
    backups.mkdir()
    (backups / "status.json").write_text('{"before": true}', encoding="utf-8")
    with lock.open("w") as held:  # another cycle holds the lock
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code, status = _run(tmp_path)
        assert code == 3
        assert status == {"before": True}  # the other run's status is untouched
    # Control: once the other run is done, the cycle runs.
    code, _ = _run(tmp_path)
    assert code == 0
