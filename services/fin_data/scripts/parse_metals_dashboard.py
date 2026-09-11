#!/usr/bin/env python3
"""Parse one saved dashboard (default offline), or fetch once with --url.

No JavaScript execution, scheduling, database access, or new dependencies.
Fields labelled by the source remain raw where their semantics are suspect.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

DEFAULT_URL = "http://101.96.243.251/share/20260831054327-ab56e727dcee/"


def txt(node) -> str:
    return node.get_text(" ", strip=True) if node else ""


def number(value: str) -> float | None:
    match = re.search(r"[-+]?\d[\d,]*(?:\.\d+)?", value)
    return float(match[0].replace(",", "")) if match else None


def table_rows(table) -> list[dict]:
    if table is None:
        return []
    headers = [txt(x) for x in table.select("th")]
    rows = []
    for tr in table.select("tr"):
        cells = [txt(x) for x in tr.find_all("td", recursive=False)]
        if cells:
            keys = (
                headers
                if len(headers) == len(cells)
                else [str(i) for i in range(len(cells))]
            )
            rows.append(dict(zip(keys, cells, strict=True)))
    return rows


def parse_html(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    result = {
        "domestic": [],
        "foreign": [],
        "arbitrage": [],
        "holdings_raw": [],
        "inventory": [],
        "research": [],
        "curves": [],
        "warnings": [],
    }
    full_text = soup.get_text(" ", strip=True)
    timestamp = re.search(r"数据更新时间[：:]\s*([\d-]+\s+[\d:]+)", full_text)
    result["source_updated_at"] = timestamp[1] if timestamp else None
    result["source_timezone"] = "unspecified (likely Asia/Shanghai)"
    for card in soup.select(".card"):
        title = txt(card.select_one(".metal-name"))
        as_of = txt(card.select_one(".ratio"))
        if "国内期货" in title:
            for row in card.select(".cn-table tr"):
                cells = row.select(".cn-cell")
                if not cells:
                    continue
                name = txt(row.select_one(".cn-name"))
                percentile = number(txt(row.select_one(".cn-pct")))
                for i, cell in enumerate(cells):
                    volume_text = txt(cell.select_one(".cn-vol"))
                    volume = number(volume_text)
                    if volume is not None and "万" in volume_text:
                        volume *= 10000
                    result["domestic"].append(
                        {
                            "name": name,
                            "role": "main" if i == 0 else "secondary",
                            "contract": txt(cell.select_one(".cn-code")),
                            "price": number(
                                txt(cell.select_one(".cn-price, .cn-price-sm"))
                            ),
                            "unit": txt(row.select_one(".cn-unit")),
                            "volume_lots_approx": volume,
                            "volume_raw": volume_text,
                            "percentile_10y": percentile if i == 0 else None,
                            "percentile_scope": "main/product only; secondary not separately supplied",
                        }
                    )
        elif title == "外盘行情":
            result["usdcny_display"] = number(as_of)
            for row in card.select("table tr"):
                cells = row.find_all("td")
                if len(cells) == 4:
                    result["foreign"].append(
                        {
                            "name": txt(cells[0]),
                            "price": number(txt(cells[1])),
                            "unit": txt(cells[2]),
                            "change_pct": number(txt(cells[3])),
                        }
                    )
            result["foreign_percentiles_raw"] = [
                txt(x) for x in card.select(".pct-row")
            ]
        elif title == "内外盘套利空间":
            for row in card.select("table tr"):
                cells = row.find_all("td")
                if len(cells) != 4:
                    continue
                for index, benchmark in ((1, "COMEX"), (2, "London")):
                    text = txt(cells[index])
                    pct = re.search(r"\(([-+\d.]+)%\)", text)
                    result["arbitrage"].append(
                        {
                            "metal": txt(cells[0]),
                            "benchmark": benchmark,
                            "profit": number(text),
                            "profit_pct": float(pct[1]) if pct else None,
                            "unit": txt(cells[3]),
                        }
                    )
            result["import_cost_details_raw"] = [
                txt(x) for x in card.select(".arb-detail .pos-title")
            ]
            result["formula_raw"] = txt(card.select_one(".hint"))
            result["warnings"].append(
                "Source profit sign interpretation is reversed: domestic minus import cost > 0 means positive gross import margin."
            )
        elif "持仓排名" in title:
            result["holdings_raw"].append(
                {
                    "title": title,
                    "as_of": as_of,
                    "contract_label": txt(card.select_one(".pos-title")),
                    "totals_raw": txt(card.select_one(".pos-total")),
                    "rows": table_rows(card.select_one("table")),
                    "semantic_status": "unverified_source_labels; 2026-09-11 fixture mismatches Tushare volume/long/short and broker alignment",
                }
            )
        elif title == "交割库库存":
            for table in card.select(".inv-table"):
                label = txt(table.find_previous_sibling("div", class_="pos-title"))
                rows = table_rows(table)
                result["inventory"].append(
                    {
                        "label": label,
                        "as_of": as_of
                        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of)
                        else None,
                        "status": "available_raw" if rows else "no_data",
                        "rows": rows,
                    }
                )
        elif "华泰期货" in title:
            content = txt(card.select_one(".research-content"))
            strategies = dict(
                re.findall(
                    r"(黄金|白银)[：:]\s*(中性|谨慎偏多|谨慎偏空|偏多|偏空)", content
                )
            )
            badge = txt(card.select_one(".research-point")).removeprefix("观点：")
            result["research"].append(
                {
                    "metal_label": title,
                    "as_of": as_of,
                    "title": txt(card.select_one(".research-title")),
                    "view_badge_raw": badge,
                    "body_strategies": strategies,
                    "view_conflict": any(v != badge for v in strategies.values()),
                    "brief": txt(card.select_one(".research-brief")),
                    "content": content,
                }
            )
    # This snapshot has inline JSON plus tooltip JavaScript. Decode JSON only.
    for script in soup.find_all("script"):
        match = re.search(r"window\.CURVES\s*=\s*", script.get_text())
        if not match:
            continue
        try:
            curves, _ = json.JSONDecoder().raw_decode(script.get_text()[match.end() :])
            for group, series in curves.items():
                for key, data in series.items():
                    dates, values = data.get("d", []), data.get("v", [])
                    if len(dates) != len(values):
                        result["warnings"].append(
                            f"{key}: curve date/value length mismatch"
                        )
                        continue
                    result["curves"].append(
                        {
                            "group": group,
                            "key": key,
                            "label": data.get("label"),
                            "count": len(dates),
                            "rows": [
                                {"date": d, "value": v}
                                for d, v in zip(dates, values, strict=True)
                            ],
                        }
                    )
        except (ValueError, TypeError, AttributeError) as exc:
            result["warnings"].append(f"CURVES parse failure: {exc}")
    expected = {
        "domestic": 4,
        "foreign": 4,
        "arbitrage": 4,
        "holdings_raw": 2,
        "inventory": 2,
        "research": 2,
    }
    for field, minimum in expected.items():
        if len(result[field]) < minimum:
            result["warnings"].append(
                f"{field}: expected >= {minimum}; got {len(result[field])}"
            )
    result["coverage"] = {
        "stable_on_fixture": [
            "contract",
            "price",
            "display_volume",
            "main_percentile",
            "foreign_price",
            "arbitrage_values",
            "research_title",
            "inline_CURVES",
        ],
        "requires_tolerance": [
            "CSS/layout",
            "rounded volume and FX",
            "source timestamps",
            "holdings semantics",
            "research view conflict",
        ],
        "unavailable_on_fixture": [
            "inventory rows/date",
            "reliable dashboard short-position ranking",
            "secondary-contract separate percentile",
            "exact unrounded volume/FX",
            "per-quote timestamp",
        ],
    }
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--html", type=Path)
    group.add_argument("--url", nargs="?", const=DEFAULT_URL)
    parser.add_argument("--save-html", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.url:
        response = httpx.get(args.url, timeout=45, follow_redirects=True)
        response.raise_for_status()
        content = response.content
        if args.save_html:
            args.save_html.parent.mkdir(parents=True, exist_ok=True)
            args.save_html.write_bytes(content)
    else:
        content = args.html.read_bytes()
    result = parse_html(content.decode("utf-8"))
    result.update(
        source=args.url or str(args.html),
        parsed_at=datetime.now(timezone.utc).isoformat(),
        sha256=hashlib.sha256(content).hexdigest(),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(
        json.dumps(
            {k: len(v) for k, v in result.items() if isinstance(v, list)},
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
