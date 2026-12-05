"""Versioned role prompts (#51): pinned, hashed, no hard-coded name."""

from __future__ import annotations

import hashlib
import tomllib
from importlib.resources import files
from pathlib import Path

import pytest

from jarvis_agents import prompts
from jarvis_agents.departments import DEPARTMENTS
from jarvis_agents.life_admin import PROMPT as LIFE_ADMIN
from jarvis_agents.personal_ceo import PLAN_PROMPT, REVIEW_PROMPT

PROMPT_DIR = Path(str(files("jarvis_agents.prompts")))


def test_every_prompt_file_is_pinned_and_every_pin_has_a_file() -> None:
    on_disk = {p.stem for p in PROMPT_DIR.glob("*.md")}
    assert on_disk == set(prompts.names())
    assert {LIFE_ADMIN, PLAN_PROMPT, REVIEW_PROMPT} <= on_disk
    assert {s.prompt for s in DEPARTMENTS.values()} <= on_disk


@pytest.mark.parametrize("name", prompts.names())
def test_prompt_matches_its_pin(name: str) -> None:
    prompt = prompts.load(name)
    data = (PROMPT_DIR / f"{name}.md").read_bytes().replace(b"\r\n", b"\n")
    assert prompt.sha256 == hashlib.sha256(data).hexdigest()
    assert prompt.version >= 1
    assert prompt.ref == f"{name}@{prompt.version}"


@pytest.mark.parametrize("name", prompts.names())
def test_prompt_uses_the_configured_name_only(name: str) -> None:
    prompt = prompts.load(name)
    assert "Jarvis" not in prompt.text
    # The Board prompt also names the member's seat, filled from code (#141).
    extra = {"member": "Skeptic"} if name == "board_member" else {}
    assert prompt.placeholders == {"assistant_name", *extra}
    assert "Friday" in prompt.render(assistant_name="Friday", **extra)


def test_render_needs_exactly_the_placeholders() -> None:
    prompt = prompts.load(LIFE_ADMIN)
    with pytest.raises(prompts.PromptError):
        prompt.render()
    with pytest.raises(prompts.PromptError):
        prompt.render(assistant_name="A", extra="x")


def test_a_changed_prompt_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    pins = tomllib.loads((PROMPT_DIR / "versions.toml").read_text(encoding="utf-8"))
    pins[LIFE_ADMIN]["sha256"] = "0" * 64
    monkeypatch.setattr(prompts, "_pins", lambda: pins)
    prompts.load.cache_clear()
    try:
        with pytest.raises(prompts.PromptError, match="version bump"):
            prompts.load(LIFE_ADMIN)
    finally:
        prompts.load.cache_clear()


@pytest.mark.parametrize("name", ["missing", "../router", "Life_Admin"])
def test_unknown_or_bad_names_are_refused(name: str) -> None:
    with pytest.raises(prompts.PromptError):
        prompts.load(name)


def test_prompt_files_ship_in_the_wheel() -> None:
    """Hatch packages everything under src/jarvis_agents, .md and .toml too."""
    pyproject = tomllib.loads(
        (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )
    wheel = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert wheel["packages"] == ["src/jarvis_agents"]
    assert "exclude" not in wheel and "only-include" not in wheel
