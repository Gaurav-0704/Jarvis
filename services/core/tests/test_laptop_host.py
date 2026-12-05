"""Laptop host settings (#136, #139): secret files, client-IP source, the app
role's login."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from jarvis_core.db import roles
from jarvis_core.secret_files import SecretFileError, read_secret_file
from jarvis_core.settings import Environment, Settings
from jarvis_guardian.crypto import generate_key

# A marker, never a real key; tests check it is absent from error messages.
SECRET = "sk-marker-value-0123456789"  # noqa: S105


@pytest.fixture(autouse=True)
def _no_railway(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "RAILWAY_ENVIRONMENT_NAME",
        "RAILWAY_ENVIRONMENT",
        "RAILWAY_PROJECT_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    for name in list(os.environ):
        if name.startswith("JARVIS_") and name != "JARVIS_TEST_DATABASE_URL":
            monkeypatch.delenv(name, raising=False)


def _secret(tmp_path: Path, content: str, mode: int = 0o600, name: str = "s") -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    path.chmod(mode)
    return path


posix_only = pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX")


# --- secret files ------------------------------------------------------------------


@posix_only
def test_secret_file_is_read_and_one_newline_removed(tmp_path: Path) -> None:
    assert read_secret_file("V_FILE", str(_secret(tmp_path, SECRET + "\n"))) == SECRET
    assert (
        read_secret_file("V_FILE", str(_secret(tmp_path, SECRET + "\r\n", name="b")))
        == SECRET
    )
    # Only one newline: other whitespace stays, so a bad key fails its own check.
    assert read_secret_file(
        "V_FILE", str(_secret(tmp_path, SECRET + "\n\n", name="c"))
    ) == (SECRET + "\n")


@posix_only
@pytest.mark.parametrize("mode", [0o640, 0o604, 0o660, 0o644, 0o602])
def test_secret_file_open_to_group_or_others_is_refused(
    tmp_path: Path, mode: int
) -> None:
    path = _secret(tmp_path, SECRET, mode)
    with pytest.raises(SecretFileError, match="group or others") as err:
        read_secret_file("V_FILE", str(path))
    assert SECRET not in str(err.value)
    # Positive control: the same file, owner-only, is read.
    path.chmod(0o400)
    assert read_secret_file("V_FILE", str(path)) == SECRET


@posix_only
def test_secret_file_symlink_missing_and_directory_are_refused(tmp_path: Path) -> None:
    target = _secret(tmp_path, SECRET)
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(SecretFileError, match="regular file"):
        read_secret_file("V_FILE", str(link))
    with pytest.raises(SecretFileError, match="not found"):
        read_secret_file("V_FILE", str(tmp_path / "absent"))
    with pytest.raises(SecretFileError, match="regular file"):
        read_secret_file("V_FILE", str(tmp_path))


@posix_only
def test_secret_file_owned_by_another_user_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _secret(tmp_path, SECRET)
    real = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: real + 1)
    with pytest.raises(SecretFileError, match="not owned"):
        read_secret_file("V_FILE", str(path))
    monkeypatch.setattr(os, "getuid", lambda: real)
    assert read_secret_file("V_FILE", str(path)) == SECRET


@posix_only
def test_secret_file_too_large_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SecretFileError, match="too large"):
        read_secret_file("V_FILE", str(_secret(tmp_path, "x" * (64 * 1024 + 1))))


@posix_only
def test_settings_read_secret_from_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = "k1:" + generate_key()
    monkeypatch.setenv(
        "JARVIS_ENCRYPTION_KEYS_FILE", str(_secret(tmp_path, key + "\n"))
    )
    settings = Settings()
    assert settings.encryption_keys is not None
    assert settings.encryption_keys.get_secret_value() == key
    settings.keyring()  # parses
    assert key in settings.secret_values()  # registered with the log redactor


@posix_only
def test_settings_refuse_variable_and_file_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JARVIS_BOOTSTRAP_TOKEN", SECRET)
    monkeypatch.setenv("JARVIS_BOOTSTRAP_TOKEN_FILE", str(_secret(tmp_path, SECRET)))
    with pytest.raises(SecretFileError, match="both set") as err:
        Settings()
    assert SECRET not in str(err.value)


@posix_only
@pytest.mark.parametrize(
    "variable", ["JARVIS_BOOTSTRAP_TOKEN", "jarvis_bootstrap_token"]
)
def test_an_empty_or_lower_case_variable_does_not_hide_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    """An empty (or lower-case) twin would win over the file and drop it
    silently (review finding 3): refused instead."""
    monkeypatch.setenv(variable, "")
    monkeypatch.setenv("JARVIS_BOOTSTRAP_TOKEN_FILE", str(_secret(tmp_path, SECRET)))
    with pytest.raises(SecretFileError, match="both set"):
        Settings()
    # Control: without the twin the file is read.
    monkeypatch.delenv(variable)
    token = Settings().bootstrap_token
    assert token is not None
    assert token.get_secret_value() == SECRET


@posix_only
def test_settings_refuse_unsafe_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "JARVIS_ANTHROPIC_API_KEY_FILE", str(_secret(tmp_path, SECRET, 0o644))
    )
    with pytest.raises(SecretFileError, match="JARVIS_ANTHROPIC_API_KEY_FILE"):
        Settings()


def test_file_variables_exist_only_for_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    # A non-secret setting has no _FILE twin: the variable is ignored.
    monkeypatch.setenv("JARVIS_RP_ID_FILE", "/nonexistent")
    assert Settings().rp_id == "localhost"


# --- client-IP source -----------------------------------------------------


def _deployed(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "environment": Environment.PRODUCTION,
        "database_url": "postgresql://u:p@db/jarvis",
        "encryption_keys": "k1:" + generate_key(),
        "name_hash_keys": "h1:" + generate_key(),
        "rp_id": "laptop.example.ts.net",
        "allowed_origins": ["https://laptop.example.ts.net"],
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def test_deployed_off_railway_needs_an_explicit_client_ip_source() -> None:
    with pytest.raises(RuntimeError, match="JARVIS_CLIENT_IP_SOURCE"):
        _deployed().validate_for_environment()
    # Positive controls: either explicit choice starts.
    _deployed(client_ip_source="peer").validate_for_environment()
    _deployed(client_ip_source="x-real-ip").validate_for_environment()


def test_peer_source_is_refused_on_railway(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "staging")
    with pytest.raises(RuntimeError, match="peer is wrong on Railway"):
        _deployed(client_ip_source="peer").validate_for_environment()
    # Control: Railway with the default still works as before.
    _deployed().validate_for_environment()


@pytest.mark.parametrize(
    ("source", "deployed", "header"),
    [
        ("auto", False, None),
        ("auto", True, "x-real-ip"),
        ("peer", True, None),
        ("peer", False, None),
        ("x-real-ip", False, "x-real-ip"),
    ],
)
def test_client_ip_header(source: str, deployed: bool, header: str | None) -> None:
    env = Environment.PRODUCTION if deployed else Environment.LOCAL
    settings = Settings(environment=env, client_ip_source=source)  # type: ignore[arg-type]
    assert settings.client_ip_header() == header


# --- the app role's login ------------------------------------------------


def test_scram_verifier_shape_and_ascii_only() -> None:
    verifier = roles.scram_sha256_verifier("correct-horse", salt=b"\x00" * 16)
    assert verifier.startswith("SCRAM-SHA-256$4096:AAAAAAAAAAAAAAAAAAAAAA==$")
    assert "correct-horse" not in verifier
    assert verifier != roles.scram_sha256_verifier("correct-horse")  # random salt
    for bad in ("", "pässword", "has space", "tab\there"):
        with pytest.raises(roles.AppRoleError):
            roles.scram_sha256_verifier(bad)


def test_app_role_logs_in_with_the_password_and_only_with_it(
    migrated_engine: Engine, db_url: str
) -> None:
    password = "laptop-app-role-" + generate_key()[:16].replace("+", "a").replace(
        "/", "b"
    )
    roles.set_app_role_login(migrated_engine, password)
    url = make_url(db_url).set(username=roles.APP_ROLE, password=password)
    engine = create_engine(url.set(drivername="postgresql+psycopg"))
    try:
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT current_user")) == roles.APP_ROLE
            roles.check_app_role(conn)  # least privilege, as the app checks at start
    finally:
        engine.dispose()
    wrong = create_engine(
        url.set(password=password + "x", drivername="postgresql+psycopg")
    )
    try:
        with pytest.raises(OperationalError), wrong.connect():
            pass
    finally:
        wrong.dispose()
    # The plain password is nowhere in the catalog.
    with migrated_engine.connect() as conn:
        stored = conn.scalar(
            text("SELECT rolpassword FROM pg_authid WHERE rolname = :r"),
            {"r": roles.APP_ROLE},
        )
    assert stored is not None
    assert stored.startswith("SCRAM-SHA-256$")
    assert password not in stored


def test_app_role_login_needs_the_role(migrated_engine: Engine) -> None:
    with pytest.raises(roles.AppRoleError, match="doesn't exist"):
        roles.set_app_role_login(migrated_engine, "pw-123", role="jarvis_missing_role")


def test_core_refuses_a_strong_db_role_when_required(
    migrated_engine: Engine, app_settings: Settings, db_url: str
) -> None:
    """``JARVIS_REQUIRE_APP_ROLE`` (#136): the laptop core holds no owner URL,
    so the least-privilege check must run without one."""
    from jarvis_core.app import create_app

    strong = app_settings.model_copy(update={"require_app_role": True})
    with pytest.raises(roles.AppRoleError, match="superuser"):
        create_app(strong)  # the test database user is a superuser
    # Control: as the app role it starts.
    password = "laptop-app-role-control-123"  # noqa: S105 (test database)
    roles.set_app_role_login(migrated_engine, password)
    app_url = make_url(db_url).set(username=roles.APP_ROLE, password=password)
    weak = strong.model_copy(
        update={
            "database_url": SecretStr(app_url.render_as_string(hide_password=False))
        }
    )
    app = create_app(weak)
    app.state.engine.dispose()
    # Control: without the flag the strong role still starts (unchanged behaviour).
    create_app(app_settings).state.engine.dispose()
