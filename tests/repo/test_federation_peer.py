"""The second test instance for the Phase 10 live gate (slice 4f, D9):
``infra/laptop/test-federation.sh`` and ``compose.peer.yaml``.

The script starts a second Compose project next to the live stack. These
tests check it can't touch the live stack's folder, tailnet, subnet or port,
and that the only Compose difference is the sidecars' serve configs, which
still pass the sidecars' own checks for the second instance's subnet (and
fail for the live one's). Every refusal has a control.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

LAPTOP = Path(__file__).resolve().parents[2] / "infra" / "laptop"
SCRIPT = LAPTOP / "test-federation.sh"
OVERRIDE = LAPTOP / "compose.peer.yaml"
CHECK = LAPTOP / "tailscale" / "check-serve.sh"
CHECK_FED = LAPTOP / "tailscale" / "check-serve-fed.sh"
TEXT = SCRIPT.read_text()
# The tools the script needs before it reaches docker; docker is left out,
# so a run that passes every check stops at "docker not found".
TOOLS = (
    "bash",
    "sh",
    "dirname",
    "realpath",
    "sed",
    "tr",
    "head",
    "grep",
    "cat",
    "wc",
    "mkdir",
    "env",
    "chmod",
    "sort",
)

needs_bash = pytest.mark.skipif(
    not all(shutil.which(t) for t in TOOLS), reason="needs bash and coreutils"
)


def _constant(name: str) -> str:
    found = re.search(rf"^{name}=([^\s#]+)", TEXT, re.MULTILINE)
    assert found, name
    return found.group(1)


# A stand-in for docker: it records each call (its JARVIS_ environment and
# arguments) and succeeds, so the script's own logic runs to the end.
FAKE_DOCKER = """#!/bin/sh
{ env | grep '^JARVIS_' | sort; echo "ARGS $*"; } >>"$FAKE_DOCKER_LOG"
"""


def _bin(tmp_path: Path, *, docker: bool) -> Path:
    path = tmp_path / "bin"
    path.mkdir(parents=True)
    for tool in TOOLS:
        found = shutil.which(tool)
        assert found
        (path / tool).symlink_to(found)
    if docker:
        fake = path / "docker"
        fake.write_text(FAKE_DOCKER)
        fake.chmod(0o755)
    return path


def _run(
    tmp_path: Path,
    *args: str,
    docker: bool = False,
    stdin: str = "",
    script: str | None = None,
    **env: str,
) -> subprocess.CompletedProcess[str]:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    full = {
        "PATH": str(_bin(tmp_path, docker=docker)),
        "HOME": str(home),
        "FAKE_DOCKER_LOG": str(tmp_path / "docker.log"),
    } | env
    return subprocess.run(  # noqa: S603 - a repo script, fixed arguments
        [shutil.which("bash") or "bash", script or str(SCRIPT), *args],
        env=full,
        capture_output=True,
        text=True,
        check=False,
        input=stdin,
        cwd=tmp_path,
    )


def _check(script: Path, prefix: str, serve: Path) -> int:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "JARVIS_TAILNET_PREFIX": prefix,
        "TS_SERVE_CONFIG": str(serve),
        "TS_CHECK_ONLY": "1",
    }
    return subprocess.run(  # noqa: S603 - a repo script, fixed arguments
        ["/bin/sh", str(script)], env=env, capture_output=True, check=False
    ).returncode


def test_the_second_instance_has_its_own_project_subnet_port_and_nodes() -> None:
    assert _constant("PROJECT") == "jarvis-b"
    # No other stack or test rig uses its subnet (they can run side by side).
    prefix = _constant("PREFIX")
    others = {
        found
        for path in LAPTOP.parent.rglob("*")
        if path.is_file() and path != SCRIPT and path.suffix in (".sh", ".yaml", ".py")
        for found in re.findall(r"172\.30\.\d+", path.read_text(errors="ignore"))
    }
    assert "172.30.47" in others  # control: the live stack is found
    assert prefix not in others
    assert _constant("PORT") not in ("8000", "18800")
    assert (_constant("APP_NODE"), _constant("FED_NODE")) == (
        "jarvis-b",
        "jarvis-b-fed",
    )
    assert 'PEER=$(realpath -m "${JARVIS_PEER_HOME:-$HOME/.jarvis-b}")' in TEXT
    assert '-p "$PROJECT"' in TEXT and "--profile federation" in TEXT


def test_the_override_changes_only_the_two_serve_configs() -> None:
    lines = [
        line
        for line in OVERRIDE.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert lines == [
        "services:",
        "  tailscale:",
        "    volumes:",
        "      - ${JARVIS_PEER_SERVE_DIR:?run this through test-federation.sh}"
        "/serve.json:/config/serve.json:ro",
        "  tailscale-fed:",
        "    volumes:",
        "      - ${JARVIS_PEER_SERVE_DIR:?run this through test-federation.sh}"
        "/serve-fed.json:/config/serve.json:ro",
    ]


@needs_bash
def test_the_serve_configs_point_at_the_second_core_and_pass_the_checks(
    tmp_path: Path,
) -> None:
    out = tmp_path / "serve"
    result = _run(tmp_path, "serve-config", str(out))
    assert result.returncode == 0, result.stderr
    prefix = _constant("PREFIX")
    for name, check in (("serve.json", CHECK), ("serve-fed.json", CHECK_FED)):
        shipped = (LAPTOP / "tailscale" / name).read_text()
        written = (out / name).read_text()
        assert written == shipped.replace("172.30.47.3", f"{prefix}.3")
        assert _check(check, prefix, out / name) == 0
        # Control: for the live stack's subnet the same file is refused.
        assert _check(check, "172.30.47", out / name) == 1


@needs_bash
@pytest.mark.parametrize(
    "peer",
    ["{home}/.jarvis", "{home}/.jarvis/b", "{home}", "/mnt/c/Users/x/.jarvis-b"],
)
def test_the_live_folder_is_refused(tmp_path: Path, peer: str) -> None:
    home = tmp_path / "home"
    result = _run(
        tmp_path,
        "up",
        JARVIS_PEER_HOME=peer.format(home=home),
        JARVIS_PEER_TAILNET="tail5678.ts.net",
    )
    assert result.returncode == 1
    assert "refusing" in result.stderr
    assert not (home / ".jarvis").exists()  # nothing written


@needs_bash
def test_the_live_tailnet_is_refused_and_another_passes(tmp_path: Path) -> None:
    live = tmp_path / "home" / ".jarvis"
    live.mkdir(parents=True)
    (live / "laptop.env").write_text("JARVIS_RP_ID=jarvis.tail1234.ts.net\n")
    same = _run(
        tmp_path / "a",
        "up",
        HOME=str(tmp_path / "home"),
        JARVIS_PEER_TAILNET="tail1234.ts.net",
    )
    assert same.returncode == 1
    assert "own_tailnet" in same.stderr
    bad = _run(
        tmp_path / "b",
        "up",
        HOME=str(tmp_path / "home"),
        JARVIS_PEER_TAILNET="tail1234.example.com",
    )
    assert (bad.returncode, "must be a tailnet name" in bad.stderr) == (1, True)
    unset = _run(tmp_path / "c", "up", HOME=str(tmp_path / "home"))
    assert (unset.returncode, "JARVIS_PEER_TAILNET" in unset.stderr) == (1, True)
    # Control: a second tailnet passes every check and stops only at docker.
    other = _run(
        tmp_path / "d",
        "up",
        HOME=str(tmp_path / "home"),
        JARVIS_PEER_TAILNET="tail5678.ts.net",
    )
    assert other.returncode == 1
    assert "docker not found" in other.stderr
    assert not (tmp_path / "home" / ".jarvis-b").exists()  # nothing written yet


@needs_bash
def test_commands_without_a_second_instance_do_nothing(tmp_path: Path) -> None:
    for command in ("status", "down", "logins"):
        result = _run(tmp_path / command, command)
        assert result.returncode == 1
        assert "run 'up' first" in result.stderr
    assert _run(tmp_path / "x", "nonsense").returncode == 2


@needs_bash
@pytest.mark.parametrize(
    "live_env", [None, "", "JARVIS_RP_ID=\n", "JARVIS_LOG_LEVEL=INFO\n"]
)
def test_without_the_live_tailnet_nothing_starts(
    tmp_path: Path, live_env: str | None
) -> None:
    """Review of #550: the live-tailnet check fails closed. With no readable
    live laptop.env, or no JARVIS_RP_ID in it, the script refuses."""
    if live_env is not None:
        live = tmp_path / "home" / ".jarvis"
        live.mkdir(parents=True)
        (live / "laptop.env").write_text(live_env)
    result = _run(tmp_path, "up", JARVIS_PEER_TAILNET="tail5678.ts.net")
    assert result.returncode == 1
    assert "refusing" in result.stderr and "live instance's tailnet" in result.stderr
    assert "docker" not in result.stderr  # stopped before anything else


def _instance(tmp_path: Path, tailnet: str = "tail5678.ts.net") -> Path:
    """A second instance's folder, as ``up`` leaves it."""
    peer = tmp_path / "home" / ".jarvis-b"
    peer.mkdir(parents=True)
    (peer / "laptop.env").write_text(
        f"JARVIS_RP_ID=jarvis-b.{tailnet}\n"
        f"JARVIS_TAILNET_PREFIX={_constant('PREFIX')}\n"
    )
    return peer


@needs_bash
def test_the_shell_cant_point_the_instance_at_the_live_stack(tmp_path: Path) -> None:
    """Review of 4f: Compose prefers exported variables to --env-file. A shell
    exporting the live stack's values must not reach the second instance."""
    peer = _instance(tmp_path)
    live = str(tmp_path / "home" / ".jarvis")
    result = _run(
        tmp_path,
        "down",
        docker=True,
        JARVIS_SECRETS_DIR=f"{live}/secrets",
        JARVIS_BACKUP_DIR=f"{live}/backups",
        JARVIS_TAILNET_PREFIX="172.30.47",
        JARVIS_CORE_PORT="8000",
        JARVIS_RP_ID="jarvis.tail1234.ts.net",
        JARVIS_MODELS_DIR="/models",
    )
    assert result.returncode == 0, result.stderr
    log = (tmp_path / "docker.log").read_text()
    assert f"JARVIS_SECRETS_DIR={peer}/secrets" in log
    assert f"JARVIS_BACKUP_DIR={peer}/backups" in log
    assert f"JARVIS_TAILNET_PREFIX={_constant('PREFIX')}" in log
    assert f"JARVIS_CORE_PORT={_constant('PORT')}" in log
    assert f"{live}/" not in log and "172.30.47" not in log
    assert "JARVIS_RP_ID" not in log  # dropped: it comes from the env file
    assert "JARVIS_MODELS_DIR=/models" in log  # the one shared, read-only path
    assert "-p jarvis-b" in log and "down" in log


@needs_bash
def test_wipe_refuses_a_folder_that_isnt_the_second_instance(tmp_path: Path) -> None:
    other = tmp_path / "home" / "other"
    other.mkdir(parents=True)
    (other / "laptop.env").write_text("JARVIS_RP_ID=jarvis.tail1234.ts.net\n")
    (other / "keep").write_text("x")
    result = _run(
        tmp_path, "wipe", docker=True, stdin="jarvis-b\n", JARVIS_PEER_HOME=str(other)
    )
    assert result.returncode == 1
    assert "isn't the second instance's folder" in result.stderr
    assert (other / "keep").exists()
    assert not (tmp_path / "docker.log").exists()  # nothing ran


@needs_bash
def test_wipe_needs_the_typed_name(tmp_path: Path) -> None:
    peer = _instance(tmp_path)
    no = _run(
        tmp_path / "no", "wipe", docker=True, stdin="yes\n", HOME=str(tmp_path / "home")
    )
    assert (no.returncode, "not wiped" in no.stderr) == (1, True)
    assert peer.exists() and not (tmp_path / "no" / "docker.log").exists()
    # Control: the name wipes (here the stand-in docker removes nothing,
    # so rmdir of the non-empty folder fails after compose down -v ran).
    yes = _run(
        tmp_path / "yes",
        "wipe",
        docker=True,
        stdin="jarvis-b\n",
        HOME=str(tmp_path / "home"),
    )
    log = (tmp_path / "yes" / "docker.log").read_text()
    assert "down -v --remove-orphans" in log
    assert f"-v {peer}:/p" in log
    assert yes.returncode != 0 or not peer.exists()


@needs_bash
def test_a_second_up_for_another_tailnet_is_refused(tmp_path: Path) -> None:
    _instance(tmp_path, "tail5678.ts.net")
    _live(tmp_path)
    result = _run(tmp_path, "up", docker=True, JARVIS_PEER_TAILNET="tail9999.ts.net")
    assert result.returncode == 1
    assert "is for another tailnet" in result.stderr
    assert "ARGS compose" not in (tmp_path / "docker.log").read_text()


@needs_bash
def test_the_root_folder_is_refused(tmp_path: Path) -> None:
    result = _run(
        tmp_path, "up", JARVIS_PEER_HOME="/", JARVIS_PEER_TAILNET="tail5678.ts.net"
    )
    assert (result.returncode, "refusing" in result.stderr) == (1, True)


@needs_bash
def test_usage_works_from_a_relative_path(tmp_path: Path) -> None:
    """Review of 4f: run as `bash infra/laptop/test-federation.sh`, the
    script changed folder before reading itself for the usage text."""
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "test-federation.sh").symlink_to(SCRIPT)
    result = _run(tmp_path, "nonsense", script="sub/test-federation.sh")
    assert result.returncode == 2
    assert "test-federation.sh up" in result.stderr


def _live(tmp_path: Path) -> None:
    live = tmp_path / "home" / ".jarvis"
    live.mkdir(parents=True, exist_ok=True)
    (live / "laptop.env").write_text("JARVIS_RP_ID=jarvis.tail1234.ts.net\n")


@needs_bash
def test_a_relative_peer_folder_is_made_absolute(tmp_path: Path) -> None:
    """Review of #550: the folder is resolved once, from the caller's folder,
    so wipe always mounts a path (never a named volume) and the guards see
    the real path."""
    peer = _instance(tmp_path)
    (peer / "keep").write_text("x")
    result = _run(
        tmp_path,
        "wipe",
        docker=True,
        stdin="jarvis-b\n",
        JARVIS_PEER_HOME="home/.jarvis-b",
    )
    log = (tmp_path / "docker.log").read_text()
    assert (
        f"-v {peer}:/p" in log
        and "--entrypoint find jarvis-core:laptop /p -mindepth 1 -delete" in log
    )
    assert "-v home/.jarvis-b" not in log
    assert result.returncode != 0 or not peer.exists()
    # A relative name that resolves to the live folder is refused too.
    _live(tmp_path)
    live = _run(
        tmp_path / "x",
        "wipe",
        stdin="jarvis-b\n",
        HOME=str(tmp_path / "home"),
        JARVIS_PEER_HOME="../home/.jarvis",
    )
    assert (live.returncode, "refusing" in live.stderr) == (1, True)


COMPOSE = LAPTOP / "compose.yaml"


def _top_level(name: str) -> list[str]:
    """The lines of one top-level section of compose.yaml."""
    lines = COMPOSE.read_text().splitlines()
    start = lines.index(f"{name}:")
    block = []
    for line in lines[start + 1 :]:
        if line and not line.startswith((" ", "#")):
            break
        block.append(line)
    return block


def test_the_live_volumes_and_networks_stay_per_project() -> None:
    """Review of #550: jarvis-b is a second project of the same compose.yaml,
    so its database is its own only while every volume and network is named
    by Compose per project: no fixed ``name:`` and nothing ``external``."""
    volumes = _top_level("volumes")
    networks = _top_level("networks")
    assert any(line.strip() == "db-data:" for line in volumes)  # control
    assert any(line.strip() == "backend:" for line in networks)  # control
    for line in volumes + networks:
        key = line.split("#", 1)[0].strip()
        assert not key.startswith(("name:", "external")), line
    # The overlay adds no volume or network of its own.
    assert "volumes:\n" not in OVERRIDE.read_text().replace("    volumes:\n", "")
    assert "networks:" not in OVERRIDE.read_text()
