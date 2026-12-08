"""Token prices and a hard spending limit for eval runs.

Prices are USD per million tokens from https://platform.claude.com/docs/en/about-claude/pricing
(checked 2026-12-08). Cache writes use the 5-minute rate, the only TTL the runner uses.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Price:
    input: float
    cache_write: float
    cache_read: float
    output: float


PRICES: dict[str, Price] = {
    "claude-haiku-5-5": Price(input=0.10, cache_write=0.125, cache_read=0.01, output=0.50),
    "claude-sonnet-5-5": Price(input=2.00, cache_write=2.50, cache_read=0.10, output=10.00),
    "claude-opus-5-5": Price(input=4.00, cache_write=5.00, cache_read=0.20, output=20.00),
}

# Claude Haiku 5.5 bills a request whose prompt is over 100K tokens at a higher rate.
# The eval prompts stay far below it; the rate is here so a cost is never understated.
LONG_PROMPT_TOKENS = 100_000
LONG_PROMPT_PRICES: dict[str, Price] = {
    "claude-haiku-5-5": Price(input=0.50, cache_write=0.625, cache_read=0.05, output=2.50),
}

USAGE_FIELDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


class BudgetExceeded(Exception):
    """The run has spent its --max-cost. No further API call is made."""


def price_for(model: str) -> Price:
    if model not in PRICES:
        raise ValueError(f"No price for model {model!r}. Add it to evals/costs.py first.")
    return PRICES[model]


def usage_dict(usage: Any) -> dict[str, int]:
    """The four billed token counts of an API response's usage object."""
    return {name: int(getattr(usage, name, 0) or 0) for name in USAGE_FIELDS}


def cost_usd(model: str, usage: dict[str, int]) -> float:
    price = price_for(model)
    prompt = usage["input_tokens"] + usage["cache_creation_input_tokens"] + usage["cache_read_input_tokens"]
    if prompt > LONG_PROMPT_TOKENS:
        price = LONG_PROMPT_PRICES.get(model, price)
    return (
        usage["input_tokens"] * price.input
        + usage["cache_creation_input_tokens"] * price.cache_write
        + usage["cache_read_input_tokens"] * price.cache_read
        + usage["output_tokens"] * price.output
    ) / 1_000_000


@dataclass
class Budget:
    """Spending so far in a run. check() is called before every API call.

    spent_usd is everything, so --max-cost covers the guard too. calls and tokens
    count the agent's own model calls; the guard's are counted separately.
    """

    model: str
    limit_usd: float
    spent_usd: float = 0.0
    tokens: dict[str, int] = field(default_factory=lambda: dict.fromkeys(USAGE_FIELDS, 0))
    calls: int = 0
    guard_usd: float = 0.0
    guard_tokens: dict[str, int] = field(default_factory=lambda: dict.fromkeys(USAGE_FIELDS, 0))
    guard_calls: int = 0

    def __post_init__(self) -> None:
        price_for(self.model)  # fail before the first call, not after it

    def check(self) -> None:
        if self.spent_usd >= self.limit_usd:
            raise BudgetExceeded(
                f"spent ${self.spent_usd:.4f} of the ${self.limit_usd:.2f} limit (--max-cost)"
            )

    def charge(self, usage: dict[str, int], model: str | None = None, purpose: str = "agent") -> float:
        """Add one API call. model defaults to the run's model; purpose is "agent" or "guard"."""
        cost = cost_usd(model or self.model, usage)
        self.spent_usd += cost
        if purpose == "guard":
            self.guard_usd += cost
            self.guard_calls += 1
            tokens = self.guard_tokens
        else:
            self.calls += 1
            tokens = self.tokens
        for name in USAGE_FIELDS:
            tokens[name] += usage[name]
        return cost
