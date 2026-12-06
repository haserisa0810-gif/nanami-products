"""Validity of ordinary issued chart URLs (not activation codes or API keys)."""

from typing import Any, Mapping

CHART_EXPIRES_DAYS = 365

# Two-person compatibility data stored in the same charts table. Every reader
# that expects one person's natal YAML must refuse these tokens.
SYNASTRY_PRODUCT_TYPES = frozenset({"western_synastry", "western_synastry_addon"})


def is_synastry_chart(chart: Mapping[str, Any] | None) -> bool:
    options = (chart or {}).get("options") or {}
    return isinstance(options, Mapping) and options.get("product_type") in SYNASTRY_PRODUCT_TYPES
