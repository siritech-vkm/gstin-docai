"""Cost of one model call in USD, from the versioned price table `prices.json` (source and date inside).

A model missing from the table gets no cost (None). The usage row is still stored, so the cost can be
filled in later. A price is never guessed.
"""

import json
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

MTOK = Decimal(1_000_000)
HAIKU_LONG_PROMPT = 100_000  # above this, Haiku 5.5 prices are higher (see the table's note)


@dataclass(frozen=True)
class Usage:
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@lru_cache
def _table() -> dict[str, dict[str, str]]:
    data = json.loads((Path(__file__).parent / "prices.json").read_text())
    return data["models"]


def cost_usd(u: Usage) -> Decimal | None:
    p = _table().get(u.model)
    if p is None:
        return None
    prompt = u.input_tokens + u.cache_read_tokens + u.cache_write_tokens
    if u.model.startswith("claude-haiku-5-5") and prompt > HAIKU_LONG_PROMPT:
        return None
    total = (
        u.input_tokens * Decimal(p["input"])
        + u.output_tokens * Decimal(p["output"])
        + u.cache_read_tokens * Decimal(p["cache_read"])
        + u.cache_write_tokens * Decimal(p["cache_write_5m"])
    )
    return (total / MTOK).quantize(Decimal("0.000001"))
