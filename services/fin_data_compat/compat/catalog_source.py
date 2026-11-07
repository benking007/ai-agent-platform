"""One immutable-by-convention directory snapshot shared by all domain bindings."""
from functools import lru_cache
import json
from pathlib import Path

from .us_products import REFERENCE_SEEDS as US_REFERENCE_SEEDS
from .hk_products import REFERENCE_SEEDS as HK_REFERENCE_SEEDS


@lru_cache(maxsize=1)
def reference_catalog():
    payload = json.loads((Path(__file__).resolve().parents[1] / "contracts/reference_catalog.json").read_text())
    known = {(row["method"], row["path"]) for row in payload["operations"]}
    extras = [row for row in (*US_REFERENCE_SEEDS, *HK_REFERENCE_SEEDS) if (row["method"], row["path"]) not in known]
    if extras:
        payload = dict(payload)
        payload["operations"] = list(payload["operations"]) + extras
        counts = dict(payload.get("categoryCounts") or {})
        for item in extras:
            cat = (item.get("categoryPath") or [item.get("category") or "其他"])[0]
            counts[cat] = counts.get(cat, 0) + 1
        payload["categoryCounts"] = counts
    return payload
