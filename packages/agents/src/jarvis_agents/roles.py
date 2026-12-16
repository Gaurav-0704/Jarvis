"""Agent roles: the model and output cap each one uses (configurable per role)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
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
    # A Board member (Phase 5, #141; owner decision 2026-12-05).
    BOARD = "board"
    # The memory extractor (Phase 13.2, #662): no tools, typed ops only.
    MEMORY = "memory"


# Owner decision 2026-11-23 (docs/phases/phase-02.md, "Model per role").
DEFAULT_MODELS: Mapping[Role, str] = {
    Role.ROUTER: "claude-sonnet-5-5",
    Role.CEO: "claude-opus-5-5",
    Role.DEPARTMENT: "claude-sonnet-5-5",
    Role.VERIFIER: "claude-sonnet-5-5",
    Role.VERIFIER_HIGH_STAKES: "claude-opus-5-5",
    Role.BOARD: "claude-sonnet-5-5",
    # Owner decision D5 (Phase 13): Haiku first, measured on the eval.
    Role.MEMORY: "claude-haiku-5-5",
}

# Hard ceiling on any single call's output, whatever the config says.
MAX_OUTPUT_TOKENS = 32_000

# Per-role output caps (owner decision 2026-11-24). A call's worst-case hold
# prices max_tokens as output, so tight caps keep holds small and stop them
# tying up the daily budget. Thinking tokens count toward the cap.
DEFAULT_MAX_TOKENS: Mapping[Role, int] = {
    # The router answers general questions itself (#616): room for a full
    # answer plus thinking, not just a routing decision. 1024 -> 4096 is an
    # owner decision 2026-12-15, supersedes 2026-11-24 (worst-case hold about
    # $0.04 a message). A reply that reaches the cap stops early and is
    # refused, not cut (#614: no retry on max_tokens).
    Role.ROUTER: 4096,
    Role.CEO: 4096,
    Role.DEPARTMENT: 4096,
    Role.VERIFIER: 1536,
    Role.VERIFIER_HIGH_STAKES: 2048,
    Role.BOARD: 1536,
    # A batch of up to 15 owner messages gives a few short ops; 2,048 leaves
    # room for thinking. Worst-case hold at Haiku: about $0.002.
    Role.MEMORY: 2048,
}


@dataclass(frozen=True)
class RoleModels:
    """Model id and output cap for every role.

    Every model must be in the price table; every cap must be between 1 and
    :data:`MAX_OUTPUT_TOKENS`.
    """

    models: Mapping[Role, str]
    max_tokens: Mapping[Role, int] = field(default_factory=lambda: DEFAULT_MAX_TOKENS)

    def __post_init__(self) -> None:
        for name, mapping in (("model", self.models), ("max_tokens", self.max_tokens)):
            missing = [r.value for r in Role if r not in mapping]
            if missing:
                msg = f"no {name} configured for roles: {', '.join(missing)}"
                raise ValueError(msg)
        for model in self.models.values():
            price_for(model)  # raises UnknownModelError for an unpriced model
        for role, cap in self.max_tokens.items():
            if not 1 <= cap <= MAX_OUTPUT_TOKENS:
                msg = f"max_tokens for {role} must be 1-{MAX_OUTPUT_TOKENS}"
                raise ValueError(msg)

    @classmethod
    def with_overrides(
        cls,
        overrides: Mapping[Role, str | None],
        max_tokens: Mapping[Role, int | None] | None = None,
    ) -> RoleModels:
        """Defaults, replaced by any non-empty override."""
        merged = dict(DEFAULT_MODELS)
        for role, model in overrides.items():
            if model is not None and model.strip():
                merged[role] = model.strip()
        caps = dict(DEFAULT_MAX_TOKENS)
        for role, cap in (max_tokens or {}).items():
            if cap is not None:
                caps[role] = cap
        return cls(models=merged, max_tokens=caps)

    def model_for(self, role: Role) -> str:
        """Return the model id for ``role``."""
        return self.models[role]

    def max_tokens_for(self, role: Role) -> int:
        """Return the output cap for ``role``."""
        return self.max_tokens[role]
