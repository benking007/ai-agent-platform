"""Daily refresh for bank indicators, sparse US financials, and feeder holdings."""

from __future__ import annotations

import json
from pathlib import Path

from clients import detail_gap_refresh as gap
from clients import eastmoney_bank_indicator as bank
from clients import eastmoney_feeder_holdings as feeder
from clients import us_sparse_fina as sparse
from cron.cron_store import BUILTIN_CRON_TASKS, SOURCE_COMMANDS


def test_bank_universe_uses_listed_and_sw_and_skips_non_banks():
    codes, meta = gap.resolve_bank_codes(
        explicit=["601398"],
        basic_rows=[
            {"ts_code": "600036.SH", "industry": "银行", "list_status": "L"},
            {"ts_code": "600000.SH", "industry": "银行", "list_status": "D"},
            {"ts_code": "601318.SH", "industry": "非银金融", "list_status": "L"},
        ],
        sw_rows=[
            {"l1_name": "银行", "l1_code": "801780.SI", "ts_code": "601988.SH"},
            {"l1_name": "非银金融", "l1_code": "801790.SI", "ts_code": "600030.SH"},
        ],
        stored=["600036"],
    )
    assert codes == ["601398", "600036", "601988"]
    assert meta["discovery_empty"] is False
    assert gap.listed_from_basic([
        {"ts_code": "601318.SH", "industry": "非银金融", "list_status": "L"},
    ]) == []


def test_empty_discovery_keeps_sample_and_flags_the_job():
    codes, meta = gap.resolve_bank_codes(explicit=[], basic_rows=[], sw_rows=[], stored=[])
    assert codes == ["600036"]
    assert meta["discovery_empty"] is True
    assert gap.resolve_sparse_codes(explicit=None, stored=[]) == ["BRK.B"]
    assert gap.resolve_feeder_codes(explicit=["000216", "000216"], stored=[]) == ["000216"]


def test_batch_retries_then_records_the_failure():
    calls = {"n": 0}

    def refresh(code):
        calls["n"] += 1
        raise TimeoutError(code)

    report = gap.run_batch(["600036"], refresh, attempts=2, pace_s=0, sleep=lambda _s: None)
    assert calls["n"] == 2
    assert report["failed"] == 1
    assert report["items"][0]["ok"] is False


def test_bank_refresh_persists_and_later_reads_skip_the_network(tmp_path, monkeypatch):
    monkeypatch.setenv("BANK_INDICATOR_DB", str(tmp_path / "bank.sqlite"))
    payload = {
        "data": [{
            "SECUCODE": "600036.SH",
            "SECURITY_NAME_ABBR": "招商银行",
            "ORG_TYPE": "银行",
            "REPORT_DATE": "2026-09-30 00:00:00",
            "NET_INTEREST_MARGIN": 1.82,
            "NONPERLOAN": 0.94,
            "BLDKBBL": 389.39,
            "HXYJBCZL": 14.39,
        }]
    }

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(payload).encode()

    calls = {"n": 0}

    def opener(request, timeout=12):
        calls["n"] += 1
        return _Resp()

    rows = bank.refresh_bank_indicator("600036.SH", opener=opener)
    assert rows[0]["nim"] == 1.82
    assert calls["n"] == 1
    loaded = bank.load_bank_indicator("600036", opener=opener)
    assert loaded[0]["cet1"] == 14.39
    assert calls["n"] == 1

    def empty_opener(request, timeout=12):
        calls["n"] += 1
        return type("_R", (), {
            "__enter__": lambda self: self,
            "__exit__": lambda self, *a: False,
            "read": lambda self: '{"data":[{"ORG_TYPE":"一般企业","REPORT_DATE":"2026-09-30"}]}'.encode(),
        })()

    assert bank.refresh_bank_indicator("601318", opener=empty_opener) == []
    assert bank.read_store("601318") == []
    assert bank.read_status("601318")["status"] == "empty"


def test_sparse_preheat_is_reused_and_empty_upstream_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("US_SPARSE_FINA_DB", str(tmp_path / "us.sqlite"))
    monkeypatch.delenv("US_SPARSE_FINA_LIVE", raising=False)
    calls = {"n": 0}

    def live(ts_code, *, limit):
        calls["n"] += 1
        return {
            "indicator": [{
                "ts_code": ts_code,
                "end_date": "20251231",
                "operate_income": 371.0,
                "parent_holder_netprofit": 67.0,
                "_source": "sec/companyfacts",
            }],
            "income": [{
                "ts_code": ts_code,
                "end_date": "20251231",
                "operate_income": 371.0,
                "n_income": 67.0,
                "_source": "sec/companyfacts",
            }],
        }

    monkeypatch.setattr(sparse, "_live_bundle", live)
    rows = sparse.refresh_sparse_fina("brk.b")
    assert rows[0]["operate_income"] == 371.0
    sparse.clear_cache()
    cached = sparse.bundle_for("BRK.B")
    assert cached["income"][0]["n_income"] == 67.0
    assert calls["n"] == 1
    assert sparse.read_status("BRK.B")["source"] == "sec/companyfacts"

    monkeypatch.setattr(sparse, "_live_bundle", lambda ts_code, *, limit: {})
    assert sparse.refresh_sparse_fina("AAPL") == []
    assert sparse.read_store("AAPL") == {}
    assert sparse.read_status("AAPL")["status"] == "empty"


def test_feeder_refresh_does_not_invent_rows(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDER_HOLDINGS_DB", str(tmp_path / "feeder.sqlite"))
    monkeypatch.setattr(feeder, "fetch_feeder_holdings", lambda code: [])
    assert feeder.refresh_feeder_holdings("000216") == []
    assert feeder.read_store("000216") == []
    assert feeder.read_status("000216")["status"] == "empty"

    monkeypatch.setattr(
        feeder,
        "fetch_feeder_holdings",
        lambda code: [{
            "symbol": "518880",
            "name": "黄金ETF华安",
            "ratio": 92.53,
            "period": "2026Q3",
            "end_date": "20260930",
            "holding_type": "fund",
            "weight_basis": "asset_allocation_fund_pct",
        }],
    )
    calls = {"n": 0}

    def fetch(code):
        calls["n"] += 1
        return [{
            "symbol": "518880",
            "name": "黄金ETF华安",
            "ratio": 92.53,
            "period": "2026Q3",
            "end_date": "20260930",
            "holding_type": "fund",
            "weight_basis": "asset_allocation_fund_pct",
        }]

    monkeypatch.setattr(feeder, "fetch_feeder_holdings", fetch)
    assert feeder.refresh_feeder_holdings("000216")[0]["symbol"] == "518880"
    loaded = feeder.load_feeder_holdings("000216.OF")
    assert loaded[0]["ratio"] == 92.53
    assert calls["n"] == 1


def test_jobs_are_registered_on_the_existing_scheduler():
    assert SOURCE_COMMANDS["bank_indicator_daily"][-2:] == ["--job", "bank"]
    assert SOURCE_COMMANDS["us_sparse_fina_daily"][-1] == "us"
    assert SOURCE_COMMANDS["feeder_holdings_daily"][-1] == "feeder"
    assert BUILTIN_CRON_TASKS["bank_indicator_daily"]["cron_expr"] == "40 18 * * 0-4"
    assert BUILTIN_CRON_TASKS["feeder_holdings_daily"]["cron_expr"] == "50 18 * * 0-4"
    assert BUILTIN_CRON_TASKS["us_sparse_fina_daily"]["cron_expr"] == "15 7 * * *"
    assert BUILTIN_CRON_TASKS["bank_indicator_daily"]["enabled"] == 1
    text = (Path(__file__).resolve().parents[1] / "cron" / "fin_data_crontab.txt").read_text(encoding="utf-8")
    jobs = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    assert not any("crawl_detail_gap_refresh.py" in line for line in jobs)
    assert "CRON_TZ=Asia/Shanghai" in jobs


def test_sparse_preheat_does_not_touch_tushare_watermarks():
    root = Path(__file__).resolve().parents[1]
    for relative in (
        "clients/us_sparse_fina.py",
        "clients/detail_gap_refresh.py",
        "crawl/crawl_detail_gap_refresh.py",
    ):
        source = (root / relative).read_text(encoding="utf-8")
        assert "advance_watermark" not in source
        assert "mirror_us_fina_indicator" not in source


def test_run_job_bank_exits_nonzero_when_only_the_floor_is_available(tmp_path, monkeypatch):
    monkeypatch.setenv("BANK_INDICATOR_DB", str(tmp_path / "bank.sqlite"))
    monkeypatch.setenv("DETAIL_GAP_PACE_S", "0")
    monkeypatch.setattr(gap, "query_listed_banks", lambda industry="银行": ([], "db down"))
    monkeypatch.setattr(gap, "query_sw_banks", lambda: ([], "no token"))
    seen = []

    def refresh(code):
        seen.append(code)
        return [{"nim": 1.82}]

    monkeypatch.setattr(bank, "refresh_bank_indicator", refresh)
    report = gap.run_job("bank", explicit=[])
    assert seen == ["600036"]
    assert report["exit_code"] == 1
    assert report["discovery_empty"] is True
