"""Parsers for the three instrument-detail gaps. No live network."""

from __future__ import annotations

from clients.eastmoney_bank_indicator import em_symbol, parse_bank_indicator
from clients.eastmoney_feeder_holdings import parse_feeder_holdings, write_store, read_store
from clients.us_sparse_fina import annual_concept_values, rows_from_concept_map, sec_ticker, SEC_SOURCE


def test_em_symbol_and_bank_parser_keep_only_disclosed_bank_fields():
    assert em_symbol("600036") == "SH600036"
    assert em_symbol("600036.SH") == "SH600036"
    assert em_symbol("000001.SZ") == "SZ000001"
    rows = parse_bank_indicator({
        "data": [
            {
                "SECUCODE": "600036.SH",
                "SECURITY_NAME_ABBR": "招商银行",
                "ORG_TYPE": "银行",
                "REPORT_DATE": "2026-09-30 00:00:00",
                "NOTICE_DATE": "2026-10-31 00:00:00",
                "REPORT_DATE_NAME": "2026三季报",
                "NET_INTEREST_MARGIN": 1.82,
                "NONPERLOAN": 0.94,
                "BLDKBBL": 389.39,
                "HXYJBCZL": 14.39,
            },
            {
                "SECUCODE": "600519.SH",
                "ORG_TYPE": "一般企业",
                "REPORT_DATE": "2026-09-30 00:00:00",
                "NET_INTEREST_MARGIN": None,
                "NONPERLOAN": None,
                "BLDKBBL": None,
                "HXYJBCZL": None,
            },
        ]
    })
    assert len(rows) == 1
    assert rows[0]["nim"] == 1.82
    assert rows[0]["npl_ratio"] == 0.94
    assert rows[0]["provision_coverage"] == 389.39
    assert rows[0]["cet1"] == 14.39
    assert rows[0]["end_date"] == "2026-09-30"


def test_feeder_parser_uses_target_etf_and_fund_sleeve_weight():
    rows = parse_feeder_holdings(
        {
            "Datas": {
                "fundStocks": [],
                "fundboods": [],
                "fundfofs": [],
                "ETFCODE": "518880",
                "ETFSHORTNAME": "黄金ETF华安",
            },
            "Expansion": "2026-09-30",
            "Success": True,
        },
        {"Datas": [{"FSRQ": "2026-09-30", "JJ": "92.53", "HB": "6.53"}]},
        fund_code="000216.OF",
    )
    assert len(rows) == 1
    assert rows[0]["symbol"] == "518880"
    assert rows[0]["name"] == "黄金ETF华安"
    assert rows[0]["ratio"] == 92.53
    assert rows[0]["period"] == "2026Q3"
    assert rows[0]["weight_basis"] == "asset_allocation_fund_pct"
    assert parse_feeder_holdings({"Datas": {"fundStocks": [], "fundfofs": []}}, fund_code="000216") == []


def test_feeder_store_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDER_HOLDINGS_DB", str(tmp_path / "feeder.sqlite"))
    rows = parse_feeder_holdings(
        {"Datas": {"ETFCODE": "518880", "ETFSHORTNAME": "黄金ETF华安"}, "Expansion": "2026-09-30"},
        {"Datas": [{"FSRQ": "2026-09-30", "JJ": 92.53}]},
        fund_code="000216",
    )
    assert write_store("000216", rows) == 1
    stored = read_store("000216")
    assert stored[0]["symbol"] == "518880"
    assert stored[0]["ratio"] == 92.53


def test_sec_concept_pivot_builds_wide_financial_rows():
    assert sec_ticker("BRK.B") == "BRK-B"
    assert sec_ticker("brk.b.us") == "BRK-B"
    values = annual_concept_values({
        "units": {
            "USD": [
                {"end": "2024-12-31", "val": 100, "form": "10-K", "fp": "FY", "filed": "2025-02-01"},
                {"end": "2025-12-31", "val": 90, "form": "10-K", "fp": "FY", "filed": "2026-02-01"},
                {"end": "2025-12-31", "val": 80, "form": "10-Q", "fp": "Q3", "filed": "2025-11-01"},
                {"end": "2025-09-30", "val": 70, "form": "10-Q", "fp": "Q3", "filed": "2025-11-01"},
            ]
        }
    })
    assert values == {"2024-12-31": 100, "2025-12-31": 90}
    tables = rows_from_concept_map(
        {
            "Revenues": {"2025-12-31": 371.0, "2024-12-31": 370.0},
            "NetIncomeLoss": {"2025-12-31": 67.0},
            "Assets": {"2025-12-31": 1222.0},
            "Liabilities": {"2025-12-31": 502.0},
            "NetCashProvidedByUsedInOperatingActivities": {"2025-12-31": 46.0},
        },
        ts_code="BRK.B",
        source=SEC_SOURCE,
        limit=2,
    )
    assert tables["indicator"][0]["end_date"] == "20251231"
    assert tables["indicator"][0]["operate_income"] == 371.0
    assert tables["indicator"][0]["parent_holder_netprofit"] == 67.0
    assert tables["income"][0]["n_income"] == 67.0
    assert tables["balancesheet"][0]["total_assets"] == 1222.0
    assert tables["cashflow"][0]["n_cashflow_act"] == 46.0
    assert len(tables["income"]) == 2
