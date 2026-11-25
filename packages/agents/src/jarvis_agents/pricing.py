"""Model prices and cost arithmetic.

Source: https://platform.claude.com/docs/en/about-claude/pricing, fetched
2026-11-23 (the page has no "last updated" date). USD per million tokens.
When prices change, update this table, the date above, and
docs/phases/phase-02.md ("Prices used") together.

Costs are ``Decimal`` so the spend ledger never accumulates float error.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from math import ceil

PRICING_SOURCE_URL = "https://platform.claude.com/docs/en/about-claude/pricing"
PRICING_FETCHED = "2026-11-23"

_MTOK = Decimal(1_000_000)
# Costs are kept to a millionth of a dollar, rounded up (never under-count).
COST_QUANTUM = Decimal("0.000001")


class UnknownModelError(ValueError):
    """A model id that has no entry in the price table."""


@dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens, by token type."""

    input: Decimal
    cache_write_5m: Decimal
    cache_write_1h: Decimal
    cache_read: Decimal
    output: Decimal


@dataclass(frozen=True)
class Usage:
    """Token counts reported by the provider for one call."""

    input_tokens: int = 0  # uncached input
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0  # includes thinking tokens

    def __post_init__(self) -> None:
        for name in (
            "input_tokens",
            "cache_write_5m_tokens",
            "cache_write_1h_tokens",
            "cache_read_tokens",
            "output_tokens",
        ):
            if getattr(self, name) < 0:
                msg = f"{name} must not be negative"
                raise ValueError(msg)


PRICES: dict[str, ModelPrice] = {
    "claude-opus-5-5": ModelPrice(
        input=Decimal("4.00"),
        cache_write_5m=Decimal("5.00"),
        cache_write_1h=Decimal("8.00"),
        cache_read=Decimal("0.20"),
        output=Decimal("20.00"),
    ),
    "claude-sonnet-5-5": ModelPrice(
        input=Decimal("2.00"),
        cache_write_5m=Decimal("2.50"),
        cache_write_1h=Decimal("4.00"),
        cache_read=Decimal("0.10"),
        output=Decimal("10.00"),
    ),
}


def price_for(model: str) -> ModelPrice:
    """Return the price entry for ``model`` or raise :class:`UnknownModelError`."""
    try:
        return PRICES[model]
    except KeyError:
        msg = f"model {model!r} is not in the price table"
        raise UnknownModelError(msg) from None


def _quantize(value: Decimal) -> Decimal:
    return value.quantize(COST_QUANTUM, rounding=ROUND_CEILING)


def cost_of(model: str, usage: Usage) -> Decimal:
    """Actual cost of one call, in USD."""
    p = price_for(model)
    total = (
        p.input * usage.input_tokens
        + p.cache_write_5m * usage.cache_write_5m_tokens
        + p.cache_write_1h * usage.cache_write_1h_tokens
        + p.cache_read * usage.cache_read_tokens
        + p.output * usage.output_tokens
    ) / _MTOK
    return _quantize(total)


def estimate_input_tokens(text: str) -> int:
    """A deliberately high token estimate for ``text``.

    Real tokenizers average several bytes per token; counting one token per
    two UTF-8 bytes (plus framing overhead) over-estimates, which is the safe
    direction for a spending check.
    """
    return ceil(len(text.encode("utf-8")) / 2) + 32


def worst_case_cost(model: str, input_tokens: int, max_tokens: int) -> Decimal:
    """Most a call can cost: all input at the highest input rate, full output.

    The highest input rate is the 1-hour cache write, so the bound holds
    whatever caching the provider applies.
    """
    if input_tokens < 0 or max_tokens < 0:
        msg = "token counts must not be negative"
        raise ValueError(msg)
    p = price_for(model)
    top_input = max(p.input, p.cache_write_5m, p.cache_write_1h)
    return _quantize((top_input * input_tokens + p.output * max_tokens) / _MTOK)
