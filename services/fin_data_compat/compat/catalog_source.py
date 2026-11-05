"""One immutable-by-convention directory snapshot shared by all domain bindings."""
from functools import lru_cache
import json
from pathlib import Path


@lru_cache(maxsize=1)
def reference_catalog():
    return json.loads((Path(__file__).resolve().parents[1] / "contracts/reference_catalog.json").read_text())
