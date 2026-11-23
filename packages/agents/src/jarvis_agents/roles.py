"""Agent roles and the model each one uses (configurable per role)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from jarvis_agents.pricing import price_for


class Role(StrEnum):
    """Who is calling the model. Each role has its own model setting."""

    ROUTER = "router"
    CEO = "ceo"
    DEPARTMENT = "department"
    VERIFIER = "verifier"
    # Verifier for results that become approval proposals. Code picks this
    # tier; an agent can't ask for a weaker one.
    VERIFIER_HIGH_STAKES = "verifier_high_stakes"


# Owner decision 2026-11-23 (docs/phases/phase-02.md, "Model per role").
DEFAULT_MODELS: Mapping[Role, str] = {
    Role.ROUTER: "claude-sonnet-5-5",
    Role.CEO: "claude-opus-5-5",
    Role.DEPARTMENT: "claude-sonnet-5-5",
    Role.VERIFIER: "claude-sonnet-5-5",
    Role.VERIFIER_HIGH_STAKES: "claude-opus-5-5",
}


@dataclass(frozen=True)
class RoleModels:
    """The model id for every role. Every model must be in the price table."""

    models: Mapping[Role, str]

    def __post_init__(self) -> None:
        missing = [r.value for r in Role if r not in self.models]
        if missing:
            msg = f"no model configured for roles: {', '.join(missing)}"
            raise ValueError(msg)
        for model in self.models.values():
            price_for(model)  # raises UnknownModelError for an unpriced model

    @classmethod
    def with_overrides(cls, overrides: Mapping[Role, str | None]) -> RoleModels:
        """Defaults, replaced by any non-empty override."""
        merged = dict(DEFAULT_MODELS)
        for role, model in overrides.items():
            if model is not None and model.strip():
                merged[role] = model.strip()
        return cls(models=merged)

    def model_for(self, role: Role) -> str:
        """Return the model id for ``role``."""
        return self.models[role]
