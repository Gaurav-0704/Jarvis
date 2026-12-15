"""infra/laptop/autostart.sh (#608), with a fake ``docker`` on PATH.

After a reboot, Docker Desktop restarts the laptop containers before WSL has
shared the bind mounts again; each start fails (exit 127, a start error kept
in State.Error) and Docker never retries. autostart.sh starts exactly those
containers again, database first, and leaves the rest alone. The real thing
needs Docker Desktop and a reboot; the owner checks it once after
registering the logon task (README, "After a reboot").
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "infra" / "laptop" / "autostart.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or os.name == "nt",
    reason="needs bash (Linux CI, the dev container)",
)

# The fake docker reads $FAKE_DIR/state, one container per line:
#   name|service|running|policy|failed|health
# and records each `start` in $FAKE_DIR/calls. A file $FAKE_DIR/fail-<name>
# holding N makes the next N starts of that container fail. `ps` lists the
# containers only for the jarvis-laptop project filter.
FAKE_DOCKER = r"""#!/usr/bin/env bash
state=$FAKE_DIR/state
case "$1" in
  info) [ -e "$FAKE_DIR/down" ] && exit 1; exit 0 ;;
  ps)
    [ "$4" = "label=com.docker.compose.project=jarvis-laptop" ] || exit 0
    grep -v '^$' "$state" | cut -d'|' -f1 ;;
  inspect)
    if [[ "$3" == *working_dir* ]]; then
      echo /home/owner/jarvis-host/infra/laptop
    elif [ "$3" = '{{if .State.Health}}{{.State.Health.Status}}{{end}}' ]; then
      grep "^$4|" "$state" | cut -d'|' -f6
    else
      shift 3
      for id in "$@"; do
        IFS='|' read -r n s r p f _ < <(grep "^$id|" "$state")
        echo "/$n|$s|$r|$p|$f"
      done
    fi ;;
  start)
    echo "$2" >> "$FAKE_DIR/calls"
    f=$FAKE_DIR/fail-$2
    if [ -s "$f" ] && [ "$(cat "$f")" -gt 0 ]; then
      echo $(( $(cat "$f") - 1 )) > "$f"
      echo "Error response from daemon: failed to fulfil mount request" >&2
      exit 1
    fi
    sed -i "s/^$2|\([^|]*\)|false|/$2|\1|true|/" "$state"
    echo "$2" ;;
  *) echo "fake docker: unexpected $*" >&2; exit 9 ;;
esac
"""

AFTER_REBOOT = [
    "jarvis-laptop-tailscale-fed-1|tailscale-fed|false|unless-stopped|failed|",
    "jarvis-laptop-core-1|core|false|unless-stopped|failed|",
    "jarvis-laptop-redactor-1|redactor|false|unless-stopped|failed|healthy",
    "jarvis-laptop-tailscale-1|tailscale|false|unless-stopped|failed|",
    "jarvis-laptop-db-1|db|false|unless-stopped|failed|healthy",
    "jarvis-laptop-migrate-1|migrate|false|no||",
]


def _run(
    tmp: Path, state: list[str], *, args: tuple[str, ...] = (), **env: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    bin_dir = tmp / "bin"
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER, "utf-8")
    docker.chmod(0o755)
    (tmp / "state").write_text("\n".join(state) + "\n", "utf-8")
    full_env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp),
        "FAKE_DIR": str(tmp),
        "JARVIS_AUTOSTART_WAIT": "0",
        "JARVIS_AUTOSTART_SETTLE": "0",
        "JARVIS_AUTOSTART_RETRY_SLEEP": "0",
        **env,
    }
    result = subprocess.run(  # noqa: S603 - fixed script, test data
        ["bash", str(SCRIPT), *args],  # noqa: S607 - bash on PATH
        env=full_env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    calls_file = tmp / "calls"
    calls = calls_file.read_text("utf-8").split() if calls_file.exists() else []
    return result, calls


def test_after_a_reboot_it_starts_what_docker_could_not_in_dependency_order(
    tmp_path: Path,
) -> None:
    result, calls = _run(tmp_path, AFTER_REBOOT)
    assert result.returncode == 0, result.stdout + result.stderr
    # compose.yaml: migrate needs db, core needs migrate (and the redactor at
    # run time), both tailnet sidecars need core.
    assert calls == [
        "jarvis-laptop-db-1",
        "jarvis-laptop-redactor-1",
        "jarvis-laptop-core-1",
        "jarvis-laptop-tailscale-1",
        "jarvis-laptop-tailscale-fed-1",
    ]
    assert "the laptop stack is back" in result.stdout
    log = (tmp_path / ".jarvis" / "autostart.log").read_text("utf-8")
    assert "started jarvis-laptop-core-1" in log


def test_it_leaves_alone_what_the_owner_stopped_and_what_runs(tmp_path: Path) -> None:
    state = [
        # Stopped by the owner: no start error, so Docker wasn't meant to run it.
        "jarvis-laptop-core-1|core|false|unless-stopped||",
        "jarvis-laptop-db-1|db|true|unless-stopped||healthy",
        # A one-off job, never restarted.
        "jarvis-laptop-migrate-1|migrate|false|no|failed|",
    ]
    result, calls = _run(tmp_path, state)
    assert result.returncode == 0
    assert calls == []
    assert "nothing to do" in result.stdout


def test_control_the_same_core_with_a_start_error_is_started(tmp_path: Path) -> None:
    state = ["jarvis-laptop-core-1|core|false|unless-stopped|failed|"]
    _, calls = _run(tmp_path, state)
    assert calls == ["jarvis-laptop-core-1"]


def test_a_start_is_retried_while_the_mounts_come_back(tmp_path: Path) -> None:
    (tmp_path / "fail-jarvis-laptop-core-1").write_text("2", "utf-8")
    state = ["jarvis-laptop-core-1|core|false|unless-stopped|failed|"]
    result, calls = _run(tmp_path, state)
    assert result.returncode == 0
    assert calls == ["jarvis-laptop-core-1"] * 3


def test_a_start_that_keeps_failing_exits_1_and_says_how_to_fix_it(
    tmp_path: Path,
) -> None:
    (tmp_path / "fail-jarvis-laptop-core-1").write_text("9", "utf-8")
    state = ["jarvis-laptop-core-1|core|false|unless-stopped|failed|"]
    result, calls = _run(tmp_path, state, JARVIS_AUTOSTART_TRIES="3")
    assert result.returncode == 1
    assert len(calls) == 3
    # The fix by hand runs from the folder the stack was started from, never
    # this checkout (its compose.yaml may be newer).
    assert "cd /home/owner/jarvis-host/infra/laptop && docker compose" in result.stdout
    assert "up -d" in result.stdout


def test_docker_never_up_exits_2_and_starts_nothing(tmp_path: Path) -> None:
    (tmp_path / "down").touch()
    result, calls = _run(tmp_path, AFTER_REBOOT)
    assert result.returncode == 2
    assert calls == []
    assert "Docker did not come up" in result.stdout


def test_dry_run_only_says_what_it_would_start(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, AFTER_REBOOT, args=("--dry-run",))
    assert result.returncode == 0
    assert calls == []
    would = [
        line.split("would start ")[1]
        for line in result.stdout.splitlines()
        if "would start " in line
    ]
    assert would == [
        "jarvis-laptop-db-1",
        "jarvis-laptop-redactor-1",
        "jarvis-laptop-core-1",
        "jarvis-laptop-tailscale-1",
        "jarvis-laptop-tailscale-fed-1",
    ]


def test_it_warns_when_run_in_a_distro_without_the_stacks_folder(
    tmp_path: Path,
) -> None:
    # The fake labels say /home/owner/jarvis-host/infra/laptop, not here.
    result, _ = _run(tmp_path, AFTER_REBOOT, WSL_DISTRO_NAME="jarvis-ci")
    assert "(jarvis-ci) doesn't have" in result.stdout
    assert "-Distro" in result.stdout


def test_the_sidecars_wait_for_the_core_even_without_db(tmp_path: Path) -> None:
    state = [
        "jarvis-laptop-tailscale-1|tailscale|false|unless-stopped|failed|",
        "jarvis-laptop-core-1|core|false|unless-stopped|failed|",
        "jarvis-laptop-db-1|db|true|unless-stopped||healthy",
    ]
    _, calls = _run(tmp_path, state)
    assert calls == ["jarvis-laptop-core-1", "jarvis-laptop-tailscale-1"]


def test_another_project_is_never_touched(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, AFTER_REBOOT, JARVIS_COMPOSE_PROJECT="jarvis-other")
    assert result.returncode == 0
    assert calls == []
    assert "no jarvis-other containers" in result.stdout


def test_no_containers_means_nothing_to_do(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, [])
    assert result.returncode == 0
    assert calls == []
    assert "no jarvis-laptop containers" in result.stdout


def test_settings_and_arguments_are_checked(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, AFTER_REBOOT, JARVIS_COMPOSE_PROJECT="x; rm -rf /")
    assert result.returncode == 2
    result, _ = _run(tmp_path, AFTER_REBOOT, args=("--now",))
    assert result.returncode == 2
    result, _ = _run(tmp_path, AFTER_REBOOT, JARVIS_AUTOSTART_WAIT="soon")
    assert result.returncode == 2
