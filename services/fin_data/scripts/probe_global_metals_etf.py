#!/usr/bin/env python3
"""Global metal ETF source probe. Offline by default; --fetch downloads missing files once.

Use a NEW --cache directory for a new observation. No production writes and no
automatic retries. Reuses installed httpx/bs4/openpyxl/PyMuPDF/yfinance only.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from itertools import pairwise
from pathlib import Path

import httpx
import openpyxl
from bs4 import BeautifulSoup

SPDR = "https://api.spdrgoldshares.com/api/v1/historical-archive"
ISHARES = {
    "iau": "https://www.ishares.com/us/products/239561/iau-ishares-gold-trust-fund",
    "slv": "https://www.ishares.com/us/products/239855/ishares-silver-trust",
}
PAGES = {
    **ISHARES,
    "sivr": "https://www.aberdeeninvestments.com/en-us/investor/investment-solutions/commodities/sivr",
    "pslv": "https://sprott.com/investment-strategies/exchange-listed-products/physical-bullion-funds/silver/",
    "zglD": "https://products.swisscanto.com/products/product/CH0139101593",
    "zsil": "https://products.swisscanto.com/products/product/CH0183135976",
    "phag": "https://www.wisdomtree.com/gb/products/commodities/wisdomtree-physical-silver",
    "wgc": "https://www.gold.org/goldhub/data/gold-etfs-holdings-and-flows",
}
SIVR_PDF = "https://www.aberdeeninvestments.com/docs?editionId=7690ff0f-7aed-44f1-b573-3146cc0d5c1e"
XML_NS = {"s": "urn:schemas-microsoft-com:office:spreadsheet"}


def num(value) -> float | None:
    try:
        value = float(str(value).replace(",", ""))
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def iso_date(value) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    for pattern in ("%d-%b-%Y", "%b %d, %Y", "%B %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(value).strip(), pattern).date().isoformat()  # noqa: DTZ007 -- date label only, not an instant
        except ValueError:
            continue
    return None


def spdr_history(content: bytes, product: str) -> list[dict]:
    workbook = openpyxl.load_workbook(
        io.BytesIO(content), read_only=True, data_only=True
    )
    try:
        sheet = workbook[f"US {product.upper()} Historical Archive"]
        iterator = iter(sheet.values)
        headers = list(next(iterator))
        rows = []
        for values in iterator:
            record = dict(zip(headers, values, strict=True))
            date = iso_date(record.get("Date"))
            tons = num(record.get("Tonnes of Gold"))
            if not date or tons is None:
                continue
            rows.append(
                {
                    "date": date,
                    "tons": tons,
                    "ounces": num(record.get("Total Ounces of Gold in the Trust")),
                    "nav_usd": num(record.get("Total Net Asset Value in the Trust")),
                    "nav_per_share": num(record.get("NAV/Share at 10:30am NYT")),
                    "close": num(record.get("Closing Price")),
                    "ounces_per_share": num(record.get("Ounces of Gold per Share")),
                }
            )
    finally:
        workbook.close()
    rows.sort(key=lambda r: r["date"])
    for previous, current in pairwise(rows):
        current["change_tons"] = round(current["tons"] - previous["tons"], 6)
    return rows


def ishares_history(content: bytes) -> list[dict]:
    # Provider emits bare ampersands in hyperlink attributes: repair only those.
    xml = re.sub(
        r"&(?!#\d+;|#x[0-9a-fA-F]+;|amp;|lt;|gt;|quot;|apos;)",
        "&amp;",
        content.decode("utf-8"),
    )
    root = ET.fromstring(xml)
    sheet = next(
        x
        for x in root.findall("s:Worksheet", XML_NS)
        if x.get(f"{{{XML_NS['s']}}}Name") == "Historical"
    )
    rows = []
    for row in sheet.findall("s:Table/s:Row", XML_NS):
        cells = []
        for cell in row.findall("s:Cell", XML_NS):
            index = int(cell.get(f"{{{XML_NS['s']}}}Index", len(cells) + 1))
            cells.extend([None] * (index - len(cells) - 1))
            cells.append(cell.findtext("s:Data", default="", namespaces=XML_NS))
        if len(cells) != 4 or not iso_date(cells[0]):
            continue
        rows.append(
            {
                "date": iso_date(cells[0]),
                "nav_per_share": num(cells[1]),
                "dividends": num(cells[2]),
                "shares_outstanding": num(cells[3]),
            }
        )
    rows.sort(key=lambda r: r["date"])
    for previous, current in pairwise(rows):
        if all(
            x is not None
            for x in (
                previous["shares_outstanding"],
                current["shares_outstanding"],
                current["nav_per_share"],
            )
        ):
            current["shares_change"] = (
                current["shares_outstanding"] - previous["shares_outstanding"]
            )
            current["flow_usd_share_proxy"] = round(
                current["shares_change"] * current["nav_per_share"], 2
            )
    return rows


def ishares_snapshot(content: bytes) -> dict:
    text = BeautifulSoup(content, "html.parser").get_text(" ", strip=True)
    result = {}
    for label, field in (
        ("Tonnes in Trust", "tons"),
        ("Ounces in Trust", "ounces"),
        ("Shares Outstanding", "shares_outstanding"),
        ("Net Assets of Fund", "nav_usd"),
    ):
        match = re.search(
            re.escape(label)
            + r"\s+\$?([\d,.]+)\s+as of\s+([A-Za-z]{3} \d{1,2}, \d{4})",
            text,
        )
        result[field] = num(match[1]) if match else None
        result[field + "_date"] = iso_date(match[2]) if match else None
    return result


def summarize(rows: list[dict]) -> dict:
    return {
        "count": len(rows),
        "first_date": rows[0]["date"] if rows else None,
        "last_date": rows[-1]["date"] if rows else None,
        "sample": rows[-5:],
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument(
        "--fx",
        type=Path,
        help="Saved fx_probe.json for matched-date tonnage flow proxies",
    )
    parser.add_argument(
        "--yahoo",
        action="store_true",
        help="One GLD history request; no retries on 429",
    )
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    manifest_path = args.cache / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    legacy_fetch = args.cache / "fetch_results.json"
    if legacy_fetch.exists():
        for entry in json.loads(legacy_fetch.read_text()):
            manifest.setdefault(entry["product"] + ".html", {}).update(entry)

    def acquire(name: str, url: str) -> bytes | None:
        path = args.cache / name
        if path.exists():
            content = path.read_bytes()
            manifest.setdefault(
                name,
                {
                    "url": url,
                    "cache_reused": True,
                    "bytes": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                },
            )
            return content
        if not args.fetch:
            return None
        try:
            response = httpx.get(
                url,
                timeout=40,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            content = response.content
            path.write_bytes(content)
            manifest[name] = {
                "url": url,
                "http_status": response.status_code,
                "bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
                "fetched_at": datetime.now(timezone.utc).isoformat(),
            }
            return content
        except httpx.HTTPError as exc:
            manifest[name] = {"url": url, "status": "error", "error": str(exc)}
            return None

    result = {"products": {}, "probed_at": datetime.now(timezone.utc).isoformat()}
    for product in ("gld", "gldm"):
        content = acquire(
            product + ".xlsx", f"{SPDR}?product={product}&exchange=NYSE&lang=en"
        )
        try:
            rows = (
                spdr_history(content, product)
                if content and content.startswith(b"PK")
                else []
            )
            result["products"][product] = {
                "status": "available" if rows else "no_data",
                "history": summarize(rows),
            }
        except (ValueError, KeyError, OSError) as exc:
            result["products"][product] = {"status": "parse_error", "error": str(exc)}
    for product, url in PAGES.items():
        content = acquire(product + ".html", url)
        if content is None:
            result["products"][product] = {"status": "not_fetched", "url": url}
            continue
        blocked = (
            b"Just a moment" in content
            or b"Access Denied" in content
            or manifest.get(product + ".html", {}).get("http_status") == 403
        )
        item = {"url": url, "status": "no_access" if blocked else "no_holdings_data"}
        if product in ISHARES:
            item["snapshot"] = ishares_snapshot(content)
            item["status"] = (
                "available"
                if item["snapshot"].get("tons") is not None
                else "no_holdings_data"
            )
            soup = BeautifulSoup(content, "html.parser")
            links = [
                a["href"]
                for a in soup.select("a[href]")
                if "Data Download" in a.get_text()
            ]
            if links:
                history = acquire(product + "_history.dat", links[0])
                try:
                    item["history"] = (
                        summarize(ishares_history(history)) if history else {"count": 0}
                    )
                except (ET.ParseError, StopIteration, ValueError) as exc:
                    item["history"] = {"status": "parse_error", "error": str(exc)}
        elif product == "wgc":
            soup = BeautifulSoup(content, "html.parser")
            item["xlsx_links"] = [
                a["href"] for a in soup.select("a[href]") if ".xlsx" in a["href"]
            ]
            item["status"] = "catalog_available_download_unverified"
            if item["xlsx_links"]:
                url = "https://www.gold.org" + item["xlsx_links"][0]
                archive = acquire("wgc.xlsx", url)
                item["download_available"] = bool(archive and archive.startswith(b"PK"))
                item["download_http_status"] = manifest.get("wgc.xlsx", {}).get(
                    "http_status"
                )
        result["products"][product] = item
    content = acquire("sivr_factsheet.pdf", SIVR_PDF)
    if content and content.startswith(b"%PDF"):
        import fitz

        with fitz.open(stream=content, filetype="pdf") as pdf:
            text = " ".join(page.get_text() for page in pdf)
        ounces = re.search(r"Number of Ounces Held\s+([\d,.]+)", text)
        date = re.search(r"as of\s+([A-Za-z]+ \d{1,2}, \d{4})", text)
        result["products"]["sivr"]["factsheet"] = {
            "status": "available" if ounces else "no_data",
            "date": iso_date(date[1]) if date else None,
            "ounces": num(ounces[1]) if ounces else None,
            "tons": round(num(ounces[1]) * 31.1034768 / 1000000, 6) if ounces else None,
            "source": SIVR_PDF,
        }
        if ounces:
            result["products"]["sivr"]["status"] = "partial_available_factsheet_only"
    if args.fx:
        quotes = json.loads(args.fx.read_text())
        prices = {
            row["trade_date"]: row["bid_close"]
            for q in quotes
            if q["params"]["ts_code"] == "XAUUSD.FXCM"
            for row in q.get("rows", [])
        }
        result["tonnage_flow_examples"] = []
        for product in ("gld", "gldm"):
            for row in result["products"][product].get("history", {}).get("sample", []):
                price = prices.get(row["date"].replace("-", ""))
                change = row.get("change_tons")
                result["tonnage_flow_examples"].append(
                    {
                        "product": product.upper(),
                        "date": row["date"],
                        "change_tons": change,
                        "xau_usd_oz": price,
                        "flow_usd_tonnage_proxy": round(
                            change * 1000000 / 31.1034768 * price, 2
                        )
                        if price is not None and change is not None
                        else None,
                        "status": "approximate_asynchronous"
                        if price is not None
                        else "missing_price",
                        "source": "SPDR tonnage delta + Tushare FXCM bid close, nominal-date match",
                    }
                )
    result["flow_limitations"] = [
        "Tonnage changes include fees/metal sales and settlement effects; not official net subscriptions.",
        "Share delta times NAV is a proxy; historical splits must be adjusted before backtesting.",
        "Missing price dates remain null. ETF trading date and FXCM GMT day are asynchronous.",
        "Deduplicate fund/share-class/listing identity before global aggregation; PSLV is a closed-end trust, PHAG an ETC.",
    ]
    if args.yahoo:
        import yfinance as yf

        try:
            history = yf.Ticker("GLD").history(
                period="5d", auto_adjust=False, timeout=10
            )
            result["yfinance"] = {
                "status": "available" if len(history) else "no_data",
                "count": len(history),
                "coverage": "share price, not physical metal tonnes",
            }
        except Exception as exc:  # noqa: BLE001 -- capture third-party probe failures as evidence
            result["yfinance"] = {
                "status": "error",
                "error": type(exc).__name__ + ": " + str(exc),
            }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    result["manifest"] = manifest
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    for product, entry in result["products"].items():
        print(
            product,
            entry["status"],
            entry.get("history", {}).get("count"),
            entry.get("snapshot", entry.get("factsheet", {})),
        )


if __name__ == "__main__":
    main()
