"""infra/laptop/backup-cycle.sh (#150, ADR 0037), with a fake backup.sh.

The harness copies the real cycle script into a temporary folder next to a
fake ``backup.sh`` (the production script has no test hook). The real
backup.sh needs Docker and age; it is covered end to end by
infra/laptop/test-laptop-stack.sh (#148). Every refusal has a control.
"""

from __future__ import annotations

import fcntl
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
    any(shutil.which(t) is None for t in ("bash", "sha256sum", "flock")),
    reason="needs bash, coreutils and flock (Linux CI, the dev container)",
)

FAKE_BACKUP = """#!/usr/bin/env bash
# Stand-in for backup.sh: one backup named FAKE_STAMP, FAKE_SIZE bytes.
set -e
cd "$JARVIS_BACKUP_DIR"
case "${FAKE_MODE:-ok}" in
  fail) echo 'pg_dump: could not connect to /secret/path' >&2; exit 1 ;;
  incomplete) head -c 10 /dev/zero > "jarvis-$FAKE_STAMP.dump.age"; exit 0 ;;
esac
head -c "${FAKE_SIZE:-1000}" /dev/zero > "jarvis-$FAKE_STAMP.dump.age"
printf 'cps' > "jarvis-$FAKE_STAMP.checkpoints.age"
sha256sum "jarvis-$FAKE_STAMP.dump.age" "jarvis-$FAKE_STAMP.checkpoints.age" \\
  > "jarvis-$FAKE_STAMP.sha256"
if [ "${FAKE_MODE:-ok}" = tampered ]; then printf x >> "jarvis-$FAKE_STAMP.dump.age"; fi
"""


def _stamp(at: datetime) -> str:
    return at.strftime("%Y%m%dT%H%M%SZ")


def _backup_set(directory: Path, at: datetime, size: int = 1000) -> str:
    """A complete backup (three files) made at ``at``."""
    directory.mkdir(parents=True, exist_ok=True)
    stamp = _stamp(at)
    (directory / f"jarvis-{stamp}.dump.age").write_bytes(b"\0" * size)
    (directory / f"jarvis-{stamp}.checkpoints.age").write_text("cps", "utf-8")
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


def _stamps(directory: Path) -> set[str]:
    return {
        p.name.removeprefix("jarvis-").removesuffix(".sha256")
        for p in directory.glob("jarvis-*.sha256")
    }


def _run(
    tmp: Path,
    *,
    mode: str = "ok",
    size: int = 1000,
    offsite: Path | None = None,
    extra: dict[str, str] | None = None,
) -> tuple[int, dict[str, object]]:
    laptop = tmp / "laptop"
    laptop.mkdir(exist_ok=True)
    shutil.copy(CYCLE, laptop / "backup-cycle.sh")
    (laptop / "backup.sh").write_text(FAKE_BACKUP, encoding="utf-8")
    backups = tmp / "backups"
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp / "home"),
        "JARVIS_ENV_FILE": str(tmp / "none.env"),
        "JARVIS_BACKUP_DIR": str(backups),
        "JARVIS_BACKUP_NOW": str(int(NOW.timestamp())),
        "FAKE_STAMP": _stamp(NOW),
        "FAKE_SIZE": str(size),
        "FAKE_MODE": mode,
        **(extra or {}),
    }
    if offsite is not None:
        env["JARVIS_BACKUP_OFFSITE_DIR"] = str(offsite)
    done = subprocess.run(  # noqa: S603 - the repo's own script, copied
        ["bash", str(laptop / "backup-cycle.sh")],  # noqa: S607 - bash on PATH
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    status_file = backups / "status.json"
    status = json.loads(status_file.read_text("utf-8")) if status_file.exists() else {}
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
        "keep_weeks": 4,
        "keep_months": 3,
        "backups_kept": 1,
    }


def test_nothing_leaves_without_an_offsite_folder(tmp_path: Path) -> None:
    _run(tmp_path)
    assert {p.name for p in tmp_path.iterdir()} == {"laptop", "backups", "home"}


def _expected_kept(stamps: list[datetime]) -> set[str]:
    """Retention as ADR 0037 states it: the last 7 days, the newest of each
    of the last 4 weeks and 3 months, and the newest."""
    ordered = sorted(stamps, reverse=True)
    keep = {_stamp(ordered[0])}
    keep |= {_stamp(t) for t in ordered if t >= NOW - timedelta(days=7)}
    weeks: list[tuple[int, int]] = []
    months: list[tuple[int, int]] = []
    for t in ordered:
        week = (t.isocalendar()[0], t.isocalendar()[1])
        if len(weeks) < 4 and week not in weeks:
            weeks.append(week)
            keep.add(_stamp(t))
        if len(months) < 3 and (t.year, t.month) not in months:
            months.append((t.year, t.month))
            keep.add(_stamp(t))
    return keep


def test_retention_keeps_days_weeks_and_months(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    old = [NOW - timedelta(days=d) for d in range(1, 121)]
    for t in old:
        _backup_set(backups, t)
    _run(tmp_path)
    assert _stamps(backups) == _expected_kept([*old, NOW])
    # Months back: a copy from October survives (the third month).
    assert any(s.startswith("202610") for s in _stamps(backups))


def test_empty_nights_cannot_delete_the_real_backups(tmp_path: Path) -> None:
    """The data-loss case: the database was reset (empty), and the night's
    dump is tiny. The shrink guard stops all pruning and flags it."""
    backups = tmp_path / "backups"
    real = [NOW - timedelta(days=d) for d in range(8, 40)]
    for t in real:
        _backup_set(backups, t, size=50_000)
    code, status = _run(tmp_path, size=200)
    assert code == 1
    assert status["error"] == "backup_suspect" and status["ok"] is True
    assert {_stamp(t) for t in real} <= _stamps(backups)  # nothing pruned
    # Control: once the owner accepts the new size, retention runs again.
    code, status = _run(
        tmp_path,
        size=200,
        extra={
            "JARVIS_BACKUP_ACCEPT_SHRINK": "1",
            "FAKE_STAMP": _stamp(NOW + timedelta(hours=1)),
        },
    )
    assert code == 0 and status["error"] is None
    assert len(_stamps(backups)) < len(real) + 1


def test_a_similar_size_is_not_suspect(tmp_path: Path) -> None:
    _backup_set(tmp_path / "backups", NOW - timedelta(days=1), size=1000)
    code, status = _run(tmp_path, size=900)
    assert code == 0 and status["error"] is None


def test_the_newest_backup_is_kept_however_old(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    only = _backup_set(backups, NOW - timedelta(days=200))
    _run(tmp_path, mode="fail")
    assert _stamps(backups) == {only}


def test_retention_runs_even_after_a_failed_backup(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    stamps = [NOW - timedelta(days=d) for d in range(1, 30)]
    for t in stamps:
        _backup_set(backups, t)
    code, status = _run(tmp_path, mode="fail")
    assert code == 1 and status["error"] == "backup_failed"
    assert _stamps(backups) == _expected_kept(stamps)


def test_old_partial_files_are_deleted(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    old = backups / "jarvis-20261101T030000Z.dump.age.partial"
    new = backups / "jarvis-20261206T020000Z.dump.age.partial"
    for p in (old, new):
        p.write_text("x", "utf-8")
    two_days_ago = (datetime.now(UTC) - timedelta(days=2)).timestamp()
    os.utime(old, (two_days_ago, two_days_ago))
    _run(tmp_path)
    assert not old.exists()
    assert new.exists()  # control: may still be being written


def test_offsite_copy_is_made_verified_and_pruned(tmp_path: Path) -> None:
    offsite = tmp_path / "offsite"
    earlier = [NOW - timedelta(days=d) for d in range(1, 120, 3)]
    for t in earlier:
        _backup_set(offsite, t)
    code, status = _run(tmp_path, offsite=offsite)
    assert code == 0
    assert status["offsite"] == "ok"
    assert status["last_offsite_success"] == "2026-12-06T03:00:00Z"
    assert _stamps(offsite) == _expected_kept([*earlier, NOW])
    raw = (tmp_path / "backups" / "status.json").read_text(encoding="utf-8")
    assert str(tmp_path) not in raw  # no path in the status


def test_an_unreachable_offsite_folder_fails_the_cycle(tmp_path: Path) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where the folder should be", encoding="utf-8")
    code, status = _run(tmp_path, offsite=blocked)
    assert code == 1
    assert status["ok"] is True and status["offsite"] == "failed"


@pytest.mark.parametrize("where", ["same", "inside"])
def test_an_offsite_folder_in_the_backup_folder_is_refused(
    tmp_path: Path, where: str
) -> None:
    backups = tmp_path / "backups"
    target = backups if where == "same" else backups / "offsite"
    code, status = _run(tmp_path, offsite=target)
    assert code == 2
    assert status == {}  # refused before anything ran
    # Control: a folder beside it is fine.
    code, _ = _run(tmp_path, offsite=tmp_path / "beside")
    assert code == 0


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
    offsite = tmp_path / "offsite"
    code, status = _run(tmp_path, mode=mode, offsite=offsite)
    assert code == 1
    assert status["ok"] is False and status["error"] == error
    assert status["last_success"] is None
    assert status["offsite"] == "failed"  # set up, but nothing good to copy
    assert not offsite.exists() or not _stamps(offsite)
    raw = (tmp_path / "backups" / "status.json").read_text(encoding="utf-8")
    assert "secret" not in raw and "pg_dump" not in raw


def test_a_failure_keeps_the_last_success_time(tmp_path: Path) -> None:
    _run(tmp_path)
    code, status = _run(tmp_path, mode="fail")
    assert code == 1
    assert status["last_success"] == "2026-12-06T03:00:00Z"


def test_leading_zero_days_are_decimal(tmp_path: Path) -> None:
    """'08' is eight days (bash would read it as invalid octal and abort)."""
    code, status = _run(tmp_path, extra={"JARVIS_BACKUP_KEEP_DAYS": "08"})
    assert code == 0
    assert status["keep_days"] == 8


def test_the_log_is_private_and_outside_the_backup_folder(tmp_path: Path) -> None:
    _run(tmp_path, mode="fail")
    assert not [p for p in (tmp_path / "backups").iterdir() if p.suffix == ".log"]
    log = tmp_path / "home" / ".jarvis" / "backup-cycle.log"
    assert log.exists()
    assert log.stat().st_mode & 0o077 == 0  # umask 077 before writing


def test_a_second_run_at_the_same_time_is_refused(tmp_path: Path) -> None:
    lock = tmp_path / "home" / ".jarvis" / "backup.lock"
    lock.parent.mkdir(parents=True)
    backups = tmp_path / "backups"
    backups.mkdir()
    (backups / "status.json").write_text('{"before": true}', encoding="utf-8")
    with lock.open("w") as held:  # a restore or another cycle holds the lock
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code, status = _run(tmp_path)
        assert code == 3
        assert status == {"before": True}
    # Control: once it's released, the cycle runs.
    code, _ = _run(tmp_path)
    assert code == 0


@pytest.mark.parametrize("script", ["backup.sh", "restore.sh", "verify-backup.sh"])
def test_the_other_backup_scripts_take_the_same_lock(script: str) -> None:
    text = (ROOT / "infra" / "laptop" / script).read_text(encoding="utf-8")
    assert "JARVIS_BACKUP_LOCK:-$HOME/.jarvis/backup.lock" in text
    assert "flock -n 9" in text


def test_the_cycle_has_no_test_hook() -> None:
    text = CYCLE.read_text(encoding="utf-8")
    assert "TEST" not in text
    assert 'bash "$HERE/backup.sh"' in text


def test_after_accepting_once_later_nights_prune_normally(tmp_path: Path) -> None:
    """The old weekly and monthly copies are big; once the owner accepts the
    new size, the next nights compare with it (not with those copies), so
    pruning resumes and deleted data isn't held for months."""
    backups = tmp_path / "backups"
    real = [NOW - timedelta(days=d) for d in range(8, 60)]
    for t in real:
        _backup_set(backups, t, size=50_000)
    code, status = _run(tmp_path, size=200)
    assert status["error"] == "backup_suspect"
    code, status = _run(
        tmp_path,
        size=200,
        extra={
            "JARVIS_BACKUP_ACCEPT_SHRINK": "1",
            "FAKE_STAMP": _stamp(NOW + timedelta(hours=1)),
        },
    )
    assert code == 0 and status["error"] is None
    for night in (1, 2):
        at = NOW + timedelta(days=night)
        code, status = _run(
            tmp_path,
            size=210,
            extra={
                "JARVIS_BACKUP_NOW": str(int(at.timestamp())),
                "FAKE_STAMP": _stamp(at),
            },
        )
        assert code == 0, night
        assert status["error"] is None, night  # not suspect: pruning runs
    assert len(_stamps(backups)) < len(real)


def test_status_file_is_readable_by_the_core(tmp_path: Path) -> None:
    """The core reads it as another user through a read-only mount; the
    script's umask 077 must not make it private (it holds no secrets)."""
    _run(tmp_path)
    mode = (tmp_path / "backups" / "status.json").stat().st_mode & 0o777
    assert mode == 0o644
