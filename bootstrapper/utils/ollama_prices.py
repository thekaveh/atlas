"""Per-token prices for the Ollama models a consumer adds (#2437).

The manifest loader checks ``model_sidecars.ollama`` prices and writes them to
``OLLAMA_CUSTOM_MODEL_PRICES`` as one JSON object, keyed by tagged model name.
litellm-init reads it back from its ``/catalog`` mount, so this module uses the
standard library only. ``OLLAMA_CUSTOM_MODELS`` stays a plain name list for the
readers that expect one.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Callable, Mapping

#: LiteLLM's ``model_info`` names, used unchanged in the manifest.
PRICE_FIELDS = ("input_cost_per_token", "output_cost_per_token")
PRICES_ENV = "OLLAMA_CUSTOM_MODEL_PRICES"

# YAML 1.1 (PyYAML) reads ``1e-7`` as text: its float form needs a dot.
_EXPONENT_TEXT = re.compile(r"[0-9]+(?:\.[0-9]*)?[eE][-+]?[0-9]+")


def tagged(name: str) -> str:
    """Ollama reads ``name`` as ``name:latest``, so both spellings share a price."""
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


def _price(raw: Any, model: str, field: str) -> float:
    number = raw
    if isinstance(raw, str) and _EXPONENT_TEXT.fullmatch(raw.strip()):
        number = float(raw)
    try:
        if isinstance(number, (int, float)) and not isinstance(number, bool):
            price = float(number)
            if math.isfinite(price) and price >= 0:
                return price
    except OverflowError:
        pass  # an integer too large for a float
    raise ValueError(
        f"Ollama model {model!r}: {field} must be a finite number, zero or more; got {raw!r}"
    )


def parse_prices(entry: Mapping[str, Any], model: str) -> dict[str, float]:
    """Both prices of one entry, or ``{}`` when it sets neither.

    One price alone is an error. LiteLLM ignores an output price without an
    input price, and it bills an input price without an output price as if the
    output were free."""
    missing = [field for field in PRICE_FIELDS if field not in entry]
    if len(missing) == len(PRICE_FIELDS):
        return {}
    if missing:
        raise ValueError(
            f"Ollama model {model!r}: a price needs {missing[0]} too; use 0 for a side that is free"
        )
    return {field: _price(entry[field], model, field) for field in PRICE_FIELDS}


def dump_prices(prices: Mapping[str, Mapping[str, float]]) -> str:
    """The ``OLLAMA_CUSTOM_MODEL_PRICES`` value; blank when nothing is priced."""
    return json.dumps(prices, separators=(",", ":"), ensure_ascii=False) if prices else ""


def load_prices(raw: str, warn: Callable[[str], None]) -> dict[str, dict[str, float]]:
    """Read the value back, keyed by tagged name. A bad entry loses only its price."""
    if not raw.strip():
        return {}
    try:
        entries = json.loads(raw)
    except ValueError as exc:
        warn(f"not valid JSON ({exc})")
        return {}
    if not isinstance(entries, dict):
        warn("not a JSON object of model prices")
        return {}
    prices: dict[str, dict[str, float]] = {}
    for model, entry in entries.items():
        try:
            price = parse_prices(entry if isinstance(entry, dict) else {}, model)
        except ValueError as exc:
            warn(str(exc))
            continue
        if price:
            prices[tagged(model)] = price
        else:
            warn(f"Ollama model {model!r} sets no {' or '.join(PRICE_FIELDS)}")
    return prices
