"""Price table, cost arithmetic and per-role model config."""

from __future__ import annotations

from decimal import ROUND_CEILING, Decimal

import pytest

from jarvis_agents.pricing import (
    PRICES,
    UnknownModelError,
    Usage,
    cost_of,
    estimate_input_tokens,
    price_for,
    worst_case_cost,
)
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels


def test_every_default_model_is_priced() -> None:
    for model in DEFAULT_MODELS.values():
        assert model in PRICES


def test_owner_decided_defaults() -> None:
    assert DEFAULT_MODELS == {
        Role.ROUTER: "claude-sonnet-5-5",
        Role.CEO: "claude-opus-5-5",
        Role.DEPARTMENT: "claude-sonnet-5-5",
        Role.VERIFIER: "claude-sonnet-5-5",
        Role.VERIFIER_HIGH_STAKES: "claude-opus-5-5",
        Role.BOARD: "claude-sonnet-5-5",  # owner decision 2026-12-05
        Role.MEMORY: "claude-haiku-5-5",  # owner decision D5 (Phase 13)
    }


@pytest.mark.parametrize(
    ("model", "field", "dollars"),
    [
        # Values from the pricing page, 2026-11-23 (see pricing.py).
        ("claude-opus-5-5", "input_tokens", "4.00"),
        ("claude-opus-5-5", "cache_write_5m_tokens", "5.00"),
        ("claude-opus-5-5", "cache_write_1h_tokens", "8.00"),
        ("claude-opus-5-5", "cache_read_tokens", "0.20"),
        ("claude-opus-5-5", "output_tokens", "20.00"),
        ("claude-sonnet-5-5", "input_tokens", "2.00"),
        ("claude-sonnet-5-5", "cache_write_5m_tokens", "2.50"),
        ("claude-sonnet-5-5", "cache_write_1h_tokens", "4.00"),
        ("claude-sonnet-5-5", "cache_read_tokens", "0.10"),
        ("claude-sonnet-5-5", "output_tokens", "10.00"),
    ],
)
def test_one_million_tokens_cost_the_listed_price(
    model: str, field: str, dollars: str
) -> None:
    assert cost_of(model, Usage(**{field: 1_000_000})) == Decimal(dollars)


@pytest.mark.parametrize(
    ("field", "small", "large"),
    [
        # Haiku 5.5, pricing page 2026-12-16: prompts up to 100K input
        # tokens, and over 100K (the whole request at the higher price).
        ("input_tokens", "0.10", "0.50"),
        ("cache_write_5m_tokens", "0.125", "0.625"),
        ("cache_write_1h_tokens", "0.20", "1.00"),
        ("cache_read_tokens", "0.01", "0.05"),
    ],
)
def test_haiku_prices_by_prompt_size(field: str, small: str, large: str) -> None:
    model = "claude-haiku-5-5"
    # 100K tokens is still the small tier: 0.1M x the per-million price.
    assert cost_of(model, Usage(**{field: 100_000})) == Decimal(small) / 10
    # One more token and every token is billed at the large tier.
    over = cost_of(model, Usage(**{field: 100_001}))
    expected = Decimal(large) * 100_001 / 1_000_000
    assert over == expected.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)


def test_haiku_output_and_the_tier_counts_every_input_kind() -> None:
    model = "claude-haiku-5-5"
    small = Usage(input_tokens=10, output_tokens=1_000_000)
    assert cost_of(model, small) == Decimal("0.500001")
    # 60K uncached + 60K cache reads = 120K prompt: the large tier.
    mixed = Usage(input_tokens=60_000, cache_read_tokens=60_000)
    assert cost_of(model, mixed) == Decimal("0.033")
    # The worst case for a large prompt uses the large tier too.
    assert worst_case_cost(model, 200_000, 0) == Decimal("0.2")
    assert worst_case_cost(model, 50_000, 0) == Decimal("0.01")


def test_cost_matches_phase_brief_estimate() -> None:
    # Router row in phase-02.md: 4K in, 0.5K out on Sonnet 5.5 = $0.013.
    usage = Usage(input_tokens=4000, output_tokens=500)
    assert cost_of("claude-sonnet-5-5", usage) == Decimal("0.013")


def test_cost_rounds_up_never_down() -> None:
    # 1 Sonnet input token = $0.000002 exactly; 1 cache-read token = $0.0000001.
    assert cost_of("claude-sonnet-5-5", Usage(cache_read_tokens=1)) == Decimal(
        "0.000001"
    )


def test_unknown_model_is_refused() -> None:
    with pytest.raises(UnknownModelError):
        price_for("claude-imaginary-9")
    with pytest.raises(UnknownModelError):
        cost_of("claude-imaginary-9", Usage(input_tokens=1))


def test_negative_usage_rejected() -> None:
    with pytest.raises(ValueError, match="negative"):
        Usage(output_tokens=-1)
    with pytest.raises(ValueError, match="negative"):
        worst_case_cost("claude-opus-5-5", -1, 10)


@pytest.mark.parametrize("model", sorted(PRICES))
def test_worst_case_bounds_any_usage_split(model: str) -> None:
    text = "x" * 4000
    estimate = estimate_input_tokens(text)
    bound = worst_case_cost(model, estimate, 1000)
    # Whatever mix of cached / uncached input the provider reports, within
    # the estimate, the real cost never exceeds the bound.
    for usage in (
        Usage(input_tokens=estimate, output_tokens=1000),
        Usage(cache_write_1h_tokens=estimate, output_tokens=1000),
        Usage(cache_write_5m_tokens=estimate, output_tokens=1000),
        Usage(cache_read_tokens=estimate, output_tokens=1000),
    ):
        assert cost_of(model, usage) <= bound


def test_estimate_over_counts_multibyte_text() -> None:
    # 1000 four-byte characters: a real tokenizer needs far fewer than 2032.
    assert estimate_input_tokens("\U0001f600" * 1000) == 2032


def test_overrides_replace_defaults() -> None:
    models = RoleModels.with_overrides(
        {Role.CEO: "claude-sonnet-5-5", Role.ROUTER: None, Role.VERIFIER: "  "}
    )
    assert models.model_for(Role.CEO) == "claude-sonnet-5-5"
    assert models.model_for(Role.ROUTER) == DEFAULT_MODELS[Role.ROUTER]
    assert models.model_for(Role.VERIFIER) == DEFAULT_MODELS[Role.VERIFIER]


def test_unpriced_override_refused() -> None:
    with pytest.raises(UnknownModelError):
        RoleModels.with_overrides({Role.VERIFIER_HIGH_STAKES: "gpt-something"})


def test_every_role_must_have_a_model() -> None:
    with pytest.raises(ValueError, match="verifier_high_stakes"):
        RoleModels(
            models={
                r: "claude-sonnet-5-5"
                for r in Role
                if r is not Role.VERIFIER_HIGH_STAKES
            }
        )


def test_default_output_caps() -> None:
    from jarvis_agents.roles import DEFAULT_MAX_TOKENS

    assert DEFAULT_MAX_TOKENS == {
        Role.ROUTER: 4096,
        Role.CEO: 4096,
        Role.DEPARTMENT: 4096,
        Role.VERIFIER: 1536,
        Role.VERIFIER_HIGH_STAKES: 2048,
        Role.BOARD: 1536,  # owner decision 2026-12-05
        Role.MEMORY: 2048,  # Phase 13.2a (#662)
    }


def test_output_cap_overrides_and_bounds() -> None:
    models = RoleModels.with_overrides({}, {Role.CEO: 2000, Role.ROUTER: None})
    assert models.max_tokens_for(Role.CEO) == 2000
    assert models.max_tokens_for(Role.ROUTER) == 4096
    with pytest.raises(ValueError, match="max_tokens for ceo"):
        RoleModels.with_overrides({}, {Role.CEO: 0})
    with pytest.raises(ValueError, match="max_tokens for ceo"):
        RoleModels.with_overrides({}, {Role.CEO: 32_001})


@pytest.mark.parametrize("role", list(Role))
def test_worst_case_hold_per_role_is_small(role: Role) -> None:
    from jarvis_agents.roles import DEFAULT_MAX_TOKENS

    # A large prompt for Phase 2: 32 KB, about 8K real tokens.
    estimate = estimate_input_tokens("x" * 32_000)
    hold = worst_case_cost(DEFAULT_MODELS[role], estimate, DEFAULT_MAX_TOKENS[role])
    # Each hold is at most about 4% of the $5 daily cap.
    assert hold <= Decimal("0.22"), (role, hold)
