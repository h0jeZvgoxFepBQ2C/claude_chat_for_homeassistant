"""Approximate API cost per chat from the token usage the API reports.

Prices are USD per million tokens (Anthropic first-party list prices as of
2026-11). The Models API doesn't expose prices, so this table needs a touch
when new models ship; unknown models simply show no cost.
"""
from __future__ import annotations

from typing import Any

# model id prefix → (input, output, cache read). Cache writes (5-min TTL)
# cost 1.25 × input. Longest matching prefix wins, so dated ids like
# claude-haiku-4-5-20251001 resolve too.
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-fable-5-2": (8.0, 40.0, 0.20),
    "claude-mythos-5-2": (8.0, 40.0, 0.20),
    "claude-fable-5-1": (10.0, 50.0, 1.0),
    "claude-fable-5": (10.0, 50.0, 1.0),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-opus-5": (5.0, 25.0, 0.50),
    "claude-opus-4": (5.0, 25.0, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-sonnet-5": (2.0, 10.0, 0.20),
    "claude-sonnet-4": (3.0, 15.0, 0.30),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-haiku-4-5": (1.0, 5.0, 0.10),
}

USAGE_FIELDS = ("input", "output", "cache_write", "cache_read")


def _price(model: str) -> tuple[float, float, float] | None:
    best = max((p for p in PRICES if model.startswith(p)), key=len, default=None)
    return PRICES[best] if best else None


def usage_from_response(usage: Any) -> dict[str, int]:
    """SDK `Usage` object → our flat counter dict."""
    get = lambda name: int(getattr(usage, name, 0) or 0)  # noqa: E731
    return {
        "input": get("input_tokens"),
        "output": get("output_tokens"),
        "cache_write": get("cache_creation_input_tokens"),
        "cache_read": get("cache_read_input_tokens"),
    }


def cost_usd(usage_by_model: dict[str, dict[str, int]]) -> float | None:
    """Total cost; None if no usage or any model has no known price."""
    if not usage_by_model:
        return None
    total = 0.0
    for model, u in usage_by_model.items():
        price = _price(model)
        if price is None:
            return None
        inp, out, read = price
        total += (
            u.get("input", 0) * inp
            + u.get("cache_write", 0) * inp * 1.25
            + u.get("cache_read", 0) * read
            + u.get("output", 0) * out
        ) / 1_000_000
    return round(total, 4)
