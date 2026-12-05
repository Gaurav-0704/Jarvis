"""Secrets read from files (``JARVIS_<NAME>_FILE``), for the laptop host (#139).

On the laptop (ADR 0017, Phase 4 decision D5) secrets are owner-only files
inside WSL, mounted into the containers as Docker secrets, instead of
environment variables. For every ``SecretStr`` setting, ``JARVIS_<NAME>_FILE``
names a file holding its value.

The file is refused (startup fails, naming the variable only, never the
value) when:
- the variable itself is also present in the environment, in any case and
  even empty (an empty variable would otherwise win and silently drop the
  file);
- the path is a symbolic link or not a regular file;
- the file is readable or writable by group or others (mode & 0o077);
- the file isn't owned by the user the process runs as;
- it is larger than :data:`MAX_BYTES` or isn't UTF-8.

The file is opened once without following links and every check runs on
that open file, so it can't be swapped between the check and the read.
One trailing newline (``\\n`` or ``\\r\\n``) is removed, since editors add it.
Any other whitespace is kept, so a malformed key still fails its own check.
"""

from __future__ import annotations

import os
import stat
from typing import Any

from pydantic import SecretStr
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource

MAX_BYTES = 64 * 1024
SUFFIX = "_FILE"


class SecretFileError(RuntimeError):
    """A ``_FILE`` secret is missing, unsafe or unreadable."""


def secret_field_names(settings_cls: type[BaseSettings]) -> list[str]:
    """The settings whose type is ``SecretStr`` (optional or not)."""
    names = []
    for name, field in settings_cls.model_fields.items():
        annotation = field.annotation
        args = getattr(annotation, "__args__", ())
        if annotation is SecretStr or SecretStr in args:
            names.append(name)
    return names


def read_secret_file(variable: str, path: str) -> str:
    """Read one secret file with the checks in the module docstring."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if os.path.islink(path):
            raise SecretFileError(f"{variable}: not a regular file") from None
        raise SecretFileError(f"{variable}: file not found or unreadable") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise SecretFileError(f"{variable}: not a regular file")
        if info.st_mode & 0o077:
            msg = f"{variable}: file is accessible by group or others (chmod 0400)"
            raise SecretFileError(msg)
        getuid = getattr(os, "getuid", None)
        if getuid is not None and info.st_uid != getuid():
            raise SecretFileError(f"{variable}: file is not owned by the service user")
        if info.st_size > MAX_BYTES:
            raise SecretFileError(f"{variable}: file is too large")
        raw = os.read(fd, MAX_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > MAX_BYTES:
        raise SecretFileError(f"{variable}: file is too large")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SecretFileError(f"{variable}: file is not UTF-8") from None
    if text.endswith("\r\n"):
        return text[:-2]
    if text.endswith("\n"):
        return text[:-1]
    return text


class SecretFileSource(PydanticBaseSettingsSource):
    """Settings source for ``JARVIS_<NAME>_FILE`` variables."""

    def __init__(self, settings_cls: type[BaseSettings], prefix: str) -> None:
        super().__init__(settings_cls)
        self._prefix = prefix

    def get_field_value(
        self, field: FieldInfo, field_name: str
    ) -> tuple[Any, str, bool]:
        """Unused: :meth:`__call__` reads every field at once."""
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        present = {name.upper() for name in os.environ}
        values: dict[str, Any] = {}
        for name in secret_field_names(self.settings_cls):
            variable = f"{self._prefix}{name.upper()}"
            path = os.environ.get(variable + SUFFIX)
            if path is None or not path.strip():
                continue
            if variable in present:
                msg = f"{variable} and {variable}{SUFFIX} are both set; use one"
                raise SecretFileError(msg)
            values[name] = read_secret_file(variable + SUFFIX, path)
        return values
