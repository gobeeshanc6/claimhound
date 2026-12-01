"""What a model call costs, from OpenRouter's published per-token prices."""

from __future__ import annotations

from decimal import Decimal
from functools import cache

import httpx

MODELS_URL = "https://openrouter.ai/api/v1/models"


@cache
def prices() -> dict[str, tuple[Decimal, Decimal]]:
    """Per-token (input, output) prices for every OpenRouter model, fetched once per process."""
    try:
        models = httpx.get(MODELS_URL, timeout=20).json()["data"]
    except (httpx.HTTPError, KeyError, ValueError):
        return {}
    return {
        model["id"]: (Decimal(model["pricing"]["prompt"]), Decimal(model["pricing"]["completion"]))
        for model in models
        if model.get("pricing")
    }


def cost(model: str, input_tokens: int, output_tokens: int, table: dict | None = None) -> Decimal:
    """The cost of a model's tokens in US dollars, or zero for a model with no published price."""
    price_in, price_out = (table if table is not None else prices()).get(
        model, (Decimal(0), Decimal(0))
    )
    return price_in * input_tokens + price_out * output_tokens
