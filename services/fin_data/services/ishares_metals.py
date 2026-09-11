"""Pure iShares tonnage parser: value and as-of must come from the same field."""

from __future__ import annotations

import html
import json
import math
import re
from datetime import datetime

from bs4 import BeautifulSoup


def parse_tonnes(content: str) -> tuple[float | None, str | None]:
    decoded = html.unescape(content)
    # Legacy AJAX embeds a JSON object per metric. Never use the first date on
    # the whole page: it can belong to bid/ask spread rather than Tonnes in Trust.
    candidates = []
    for match in re.finditer(
        r'\{[^{}]*"label"\s*:\s*"Tonnes in Trust"[^{}]*\}', decoded
    ):
        try:
            field = json.loads(match[0])
            candidates.append(
                (field.get("formattedValue"), field.get("formattedAsOfDate"))
            )
        except ValueError:
            continue
    text = BeautifulSoup(content, "html.parser").get_text(" ", strip=True)
    match = re.search(
        r"Tonnes in Trust\s+([\d,.]+)\s+as of\s+([A-Za-z]+ \d{1,2}, \d{4})", text
    )
    if match:
        candidates.append((match[1], match[2]))
    for number, day in candidates:
        try:
            tons = float(str(number).replace(",", ""))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(tons) or tons <= 0:
            continue
        for pattern in ("%b %d, %Y", "%B %d, %Y"):
            try:
                parsed = datetime.strptime(str(day), pattern).date()  # noqa: DTZ007 -- issuer date label
                return tons, parsed.isoformat()
            except ValueError:
                continue
    return None, None
