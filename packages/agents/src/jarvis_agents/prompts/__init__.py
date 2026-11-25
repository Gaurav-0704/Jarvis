"""Versioned role prompts (#51).

Each prompt is a Markdown file in this package. ``versions.toml`` pins every
prompt to a version number and the SHA-256 of its file. :func:`load` refuses
a prompt whose file doesn't match its pin, so prompt text can't change
without a version bump that shows up in review. The version and digest go
into the audit details of every agent step, so a result can be traced to
the exact prompt text that produced it.

Prompts are instructions, not a security boundary: every limit (no tools,
scope, budget, approval) is enforced in code.

Placeholders are ``{{name}}`` and are filled by :meth:`Prompt.render`.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass
from functools import cache
from importlib.resources import files

_PLACEHOLDER = re.compile(r"\{\{([a-z_]+)\}\}")
_NAME = re.compile(r"[a-z][a-z0-9_]*")


class PromptError(RuntimeError):
    """A prompt file is missing, unpinned, or doesn't match its pin."""


@dataclass(frozen=True)
class Prompt:
    """One role prompt at a pinned version."""

    name: str
    version: int
    sha256: str
    text: str

    @property
    def ref(self) -> str:
        """Short reference for audit details, e.g. ``life_admin@1``."""
        return f"{self.name}@{self.version}"

    @property
    def placeholders(self) -> frozenset[str]:
        """Placeholder names the text uses."""
        return frozenset(_PLACEHOLDER.findall(self.text))

    def render(self, **values: str) -> str:
        """Fill every placeholder. Missing or extra values are an error."""
        if set(values) != self.placeholders:
            msg = f"prompt {self.name} needs {sorted(self.placeholders)}"
            raise PromptError(msg)
        return _PLACEHOLDER.sub(lambda m: values[m.group(1)], self.text)


def _pins() -> dict[str, dict[str, object]]:
    raw = files(__name__).joinpath("versions.toml").read_text(encoding="utf-8")
    return tomllib.loads(raw)


def names() -> list[str]:
    """Every pinned prompt name."""
    return sorted(_pins())


@cache
def load(name: str) -> Prompt:
    """The pinned prompt ``name``, checked against its digest."""
    if not _NAME.fullmatch(name):
        msg = "bad prompt name"
        raise PromptError(msg)
    pin = _pins().get(name)
    if pin is None:
        msg = f"prompt {name} is not pinned in versions.toml"
        raise PromptError(msg)
    try:
        raw = files(__name__).joinpath(f"{name}.md").read_bytes()
    except FileNotFoundError:
        msg = f"prompt file {name}.md is missing"
        raise PromptError(msg) from None
    # Line endings are normalised, so a Windows checkout hashes the same.
    data = raw.replace(b"\r\n", b"\n")
    digest = hashlib.sha256(data).hexdigest()
    version, expected = pin.get("version"), pin.get("sha256")
    if not isinstance(version, int) or version < 1 or digest != expected:
        msg = f"prompt {name} changed without a version bump in versions.toml"
        raise PromptError(msg)
    return Prompt(name=name, version=version, sha256=digest, text=data.decode())
