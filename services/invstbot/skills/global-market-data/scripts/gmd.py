#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Global Market Data CLI — 美股/商品/宏观/新闻 多数据源聚合工具（自动路由 + 故障转移）

数据源（按功能优先级；Yahoo/yfinance 不放在 auto 首选）：
  FRED                         → 宏观 + 美股/日经指数、VIX、即期汇率、EIA 能源现货日收盘
  Twelve Data / FMP            → 个股 ETF 行情、财务、概况（auto 首选官方 REST）
  yfinance                     → auto 最后备选；期权链 / 机构 TOP10 / ZQ=F / Yahoo 一致预期仅此源
  SEC EDGAR                    → 公司文件/内部人交易(Form 4)/机构持仓(13F-HR)
  Finnhub                      → 公司/大盘新闻、分析师推荐、IPO、估值指标、开盘状态
  US Treasury                  → 日度国债收益率曲线

用法示例：
  gmd.py bars AAPL --start 2026-01-01 --limit 120
  gmd.py bars 标普500 --start 2016-01-01
  gmd.py quote 纳指
  gmd.py quote MSFT
  gmd.py indicators AAPL --type RSI --period 14
  gmd.py financials AAPL --statement income --period annual
  gmd.py overview TSLA
  gmd.py filings AAPL --type 10-K --limit 5
  gmd.py insider NVDA --limit 10
  gmd.py holdings13f 1067983 --limit 20          # 伯克希尔 CIK
  gmd.py news AAPL --limit 5
  gmd.py news --limit 8
  gmd.py recommendations AAPL
  gmd.py ipo --limit 10
  gmd.py overview AAPL --source finnhub
  gmd.py market-status
  gmd.py macro GDP --limit 12
  gmd.py yields --limit 5
  gmd.py commodity gold --limit 60               # 黄金现货（默认）
  gmd.py commodity gold --kind futures --limit 8 # COMEX，新浪日K
  gmd.py commodity gold --kind sge --limit 8     # 上金所 Au99.99
  gmd.py search "apple"
  gmd.py sources                                # 各数据源健康检查
  gmd.py config set twelve_data_key <key>       # 配置 Twelve Data key
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from providers import common  # noqa: E402
from providers import commodity_catalog as cc  # noqa: E402
from providers import dealcharts_provider as dc  # noqa: E402
from providers import eurostat_provider as eurostat  # noqa: E402
from providers import finnhub_provider as finnhub  # noqa: E402
from providers import fmp_provider as fmp  # noqa: E402
from providers import fred_provider as fred  # noqa: E402
from providers import imf_weo  # noqa: E402
from providers import oecd_provider as oecd  # noqa: E402
from providers import sec_provider as sec  # noqa: E402
from providers import naver_provider as naver  # noqa: E402
from providers import sina_provider as sina  # noqa: E402
from providers import td_provider as td  # noqa: E402
from providers import treasury_provider as treasury  # noqa: E402
from providers import yf_provider as yf  # noqa: E402

common.ensure_utf8()

SOURCE_LABEL = {
    "yfinance": "Yahoo 免费，无需注册",
    "twelve_data": "Twelve Data（免费 key / demo）",
    "fmp": "FMP Financial Modeling Prep（需免费 key）",
    "sec_edgar": "美国证监会官方，免费",
    "fred": "圣路易斯联储官方，需免费 key",
    "imf_weo": "IMF WEO 官方 SDMX，无 key",
    "oecd": "OECD Economic Outlook 官方 SDMX，无 key",
    "eurostat": "欧统局官方 JSON-stat，无 key",
    "finnhub": "Finnhub（需免费 key）",
    "treasury": "美国财政部官方日度收益率曲线，无 key",
    "sina": "新浪外盘日K / 上金所，免 key",
    "naver": "Naver Finance 韩股行情/财报/指数，免 key",
}


# ---------------------------------------------------------------- 故障转移
def run_chain(chain, *args, **kwargs):
    """chain: [(provider_func, source_name), ...] 依次尝试，返回 (rows, meta, source)"""
    errors = []
    for fn, src in chain:
        try:
            rows, meta = fn(*args, **kwargs)
            if rows:
                return rows, meta, src
            errors.append(f"{src}: 返回空")
        except Exception as e:
            errors.append(f"{src}: {e}")
    raise RuntimeError("；".join(errors) or "所有数据源均不可用")


def _lock_source(args, allowed):
    src = getattr(args, "source", "auto")
    if src not in allowed:
        raise SystemExit(f"[错误] 该命令不支持 --source {src}（可用: {', '.join(allowed)}）")


def _finish(rows, meta, src, fmt, output, columns=None):
    # 每次查询都显式提示本次数据来源（写入 stderr 不污染 json 输出；json 的 meta.source 同样标注）
    label = SOURCE_LABEL.get(src, "")
    print(f"✔ 本次数据来源: {src}{f'（{label}）' if label else ''}", file=sys.stderr)
    common.write_records(rows, fmt=fmt, output=output, columns=columns, source=src, meta={"query": meta})


# ---------------------------------------------------------------- 子命令实现
def cmd_bars(args):
    if cc.yahoo_futures_blocked(args.symbol):
        raise SystemExit("[错误] 黄金/白银 COMEX 期货用 commodity gold --kind futures（新浪日K），不要 bars GC=F")
    kr = naver.is_kr_symbol(args.symbol)
    if kr:
        _lock_source(args, ("auto", "naver"))
        if args.source in ("auto", "naver"):
            rows, meta, src = run_chain(
                [(lambda *a, **k: naver.bars(*a, **k), naver.NAME)],
                args.symbol, args.interval, args.start, args.end, args.limit, not args.unadjusted,
            )
            cols = ["date", "open", "high", "low", "close", "adj_close", "volume", "foreign_retention_rate"]
            _finish(rows, meta, src, args.format, args.output, cols)
            return
        raise SystemExit("[错误] 韩股/韩指 bars 只支持 --source auto 或 naver")
    _lock_source(args, ("auto", "yf", "twelve", "fmp", "fred"))
    fred_hit = fred.is_market_symbol(args.symbol)
    if args.source == "fred" and not fred_hit:
        raise SystemExit(f"[错误] {args.symbol} 不是 FRED 行情序列（指数/VIX/即期汇率/能源现货）")
    if fred_hit and args.source in ("auto", "fred"):
        rows, meta, src = run_chain(
            [(lambda *a, **k: fred.market_bars(*a, **k), fred.NAME)],
            args.symbol, args.interval, args.start, args.end, args.limit, not args.unadjusted,
        )
        _finish(rows, meta, src, args.format, args.output,
                ["date", "open", "high", "low", "close", "adj_close", "volume"])
        return

    def _td_bars(symbol, interval, start, end, limit, adjusted):
        return td.bars(symbol, interval, start, end, limit)

    def _fmp_bars(symbol, interval, start, end, limit, adjusted):
        return fmp.bars(symbol, interval, start, end, limit)

    if args.source == "auto":
        chain = [
            (lambda *a, **k: _td_bars(*a, **k), td.NAME),
            (lambda *a, **k: _fmp_bars(*a, **k), fmp.NAME),
            (lambda *a, **k: yf.bars(*a, **k), yf.NAME),
        ]
    elif args.source == "twelve":
        chain = [(lambda *a, **k: _td_bars(*a, **k), td.NAME)]
    elif args.source == "fmp":
        chain = [(lambda *a, **k: _fmp_bars(*a, **k), fmp.NAME)]
    else:
        chain = [(lambda *a, **k: yf.bars(*a, **k), yf.NAME)]
    rows, meta, src = run_chain(chain, args.symbol, args.interval, args.start, args.end, args.limit, not args.unadjusted)
    _finish(rows, meta, src, args.format, args.output,
            ["date", "open", "high", "low", "close", "adj_close", "volume"])


def cmd_quote(args):
    if cc.yahoo_futures_blocked(args.symbol):
        raise SystemExit("[错误] 黄金/白银 COMEX 用 commodity gold --kind futures 或 --kind spot，不要 quote GC=F")
    kr = naver.is_kr_symbol(args.symbol)
    if kr:
        _lock_source(args, ("auto", "naver"))
        if args.source in ("auto", "naver"):
            rows, meta, src = run_chain([(lambda *a, **k: naver.quote(*a, **k), naver.NAME)], args.symbol)
            _finish(rows, meta, src, args.format, args.output,
                    ["symbol", "name", "datetime", "price", "change", "change_percent", "open", "high", "low",
                     "volume", "previous_close", "market_cap", "currency", "exchange"])
            return
        raise SystemExit("[错误] 韩股/韩指 quote 只支持 --source auto 或 naver")
    _lock_source(args, ("auto", "yf", "twelve", "fmp", "fred"))
    fred_hit = fred.is_market_symbol(args.symbol)
    if args.source == "fred" and not fred_hit:
        raise SystemExit(f"[错误] {args.symbol} 不是 FRED 行情序列（指数/VIX/即期汇率/能源现货）")
    if fred_hit and args.source in ("auto", "fred"):
        rows, meta, src = run_chain([(lambda *a, **k: fred.market_quote(*a, **k), fred.NAME)], args.symbol)
        _finish(rows, meta, src, args.format, args.output,
                ["symbol", "datetime", "price", "change", "change_percent", "open", "high", "low", "volume",
                 "previous_close", "market_cap", "currency", "name"])
        return
    if args.source == "auto":
        chain = [
            (lambda *a, **k: td.quote(*a, **k), td.NAME),
            (lambda *a, **k: fmp.quote(*a, **k), fmp.NAME),
            (lambda *a, **k: yf.quote(*a, **k), yf.NAME),
        ]
    elif args.source == "twelve":
        chain = [(lambda *a, **k: td.quote(*a, **k), td.NAME)]
    elif args.source == "fmp":
        chain = [(lambda *a, **k: fmp.quote(*a, **k), fmp.NAME)]
    else:
        chain = [(lambda *a, **k: yf.quote(*a, **k), yf.NAME)]
    rows, meta, src = run_chain(chain, args.symbol)
    _finish(rows, meta, src, args.format, args.output,
            ["symbol", "datetime", "price", "change", "change_percent", "open", "high", "low", "volume",
             "previous_close", "market_cap", "currency"])


def cmd_indicators(args):
    if str(args.type).lower() in ("list", "list-types", "help"):
        print("Twelve Data 支持的技术指标：")
        for i in range(0, len(td.INDICATORS), 8):
            print("  " + ", ".join(td.INDICATORS[i:i + 8]))
        return
    _lock_source(args, ("auto", "twelve"))
    rows, meta, src = run_chain([(lambda *a, **k: td.indicators(*a, **k), td.NAME)],
                                args.symbol, args.type, args.interval, args.period, args.limit)
    _finish(rows, meta, src, args.format, args.output)


def cmd_financials(args):
    kr = naver.is_kr_symbol(args.symbol)
    if kr:
        _lock_source(args, ("auto", "naver"))
        if args.source in ("auto", "naver"):
            rows, meta, src = run_chain(
                [(lambda *a, **k: naver.financials(*a, **k), naver.NAME)],
                args.symbol, args.statement, args.period, args.limit,
            )
            _finish(rows, meta, src, args.format, args.output,
                    ["symbol", "period", "period_key", "is_consensus", "metric_ko", "metric_zh", "value", "unit"])
            return
        raise SystemExit("[错误] 韩股 financials 只支持 --source auto 或 naver")
    _lock_source(args, ("auto", "yf", "fmp", "sec"))
    if args.source == "auto":
        chain = [
            (lambda *a, **k: fmp.financials(*a, **k), fmp.NAME),
            (lambda *a, **k: sec.financials(*a, **k), sec.NAME),
            (lambda *a, **k: yf.financials(*a, **k), yf.NAME),
        ]
    elif args.source == "fmp":
        chain = [(lambda *a, **k: fmp.financials(*a, **k), fmp.NAME)]
    elif args.source == "sec":
        chain = [(lambda *a, **k: sec.financials(*a, **k), sec.NAME)]
    else:
        chain = [(lambda *a, **k: yf.financials(*a, **k), yf.NAME)]
    rows, meta, src = run_chain(chain, args.symbol, args.statement, args.period, args.limit)
    _finish(rows, meta, src, args.format, args.output)


def cmd_overview(args):
    kr = naver.is_kr_symbol(args.symbol)
    if kr:
        _lock_source(args, ("auto", "naver"))
        if args.source in ("auto", "naver"):
            rows, meta, src = run_chain([(lambda *a, **k: naver.overview(*a, **k), naver.NAME)], args.symbol)
            _finish(rows, meta, src, args.format, args.output)
            return
        raise SystemExit("[错误] 韩股 overview 只支持 --source auto 或 naver")
    _lock_source(args, ("auto", "yf", "fmp", "twelve", "finnhub"))
    if args.source == "auto":
        chain = [
            (lambda *a, **k: fmp.overview(*a, **k), fmp.NAME),
            (lambda *a, **k: td.fundamentals(*a, **k), td.NAME),
            (lambda *a, **k: yf.overview(*a, **k), yf.NAME),
            (lambda *a, **k: finnhub.overview(*a, **k), finnhub.NAME),
        ]
    elif args.source == "fmp":
        chain = [(lambda *a, **k: fmp.overview(*a, **k), fmp.NAME)]
    elif args.source == "twelve":
        chain = [(lambda *a, **k: td.fundamentals(*a, **k), td.NAME)]
    elif args.source == "finnhub":
        chain = [(lambda *a, **k: finnhub.overview(*a, **k), finnhub.NAME)]
    else:
        chain = [(lambda *a, **k: yf.overview(*a, **k), yf.NAME)]
    rows, meta, src = run_chain(chain, args.symbol)
    _finish(rows, meta, src, args.format, args.output)


def cmd_estimates(args):
    """分析师一致预期（FMP，免费档年度）"""
    _lock_source(args, ("auto", "fmp"))
    rows, meta, src = run_chain([(lambda *a, **k: fmp.estimates(*a, **k), fmp.NAME)],
                                args.symbol, args.period, args.limit)
    _finish(rows, meta, src, args.format, args.output,
            ["fiscal_date", "revenueLow", "revenueHigh", "revenueAvg", "ebitdaAvg",
             "netIncomeAvg", "epsLow", "epsHigh", "epsAvg", "numberOfAnalysts"])


def cmd_consensus(args):
    """Yahoo 一致预期 / 上修下修 / 目标价（不是 FactSet 终端）"""
    _lock_source(args, ("auto", "yf"))
    rows, meta, src = run_chain([(lambda *a, **k: yf.consensus(*a, **k), yf.NAME)],
                                args.symbol, args.kind)
    _finish(rows, meta, src, args.format, args.output)


def cmd_fedwatch(args):
    """30 天联邦基金期货隐含利率（ZQ=F）。不是 CME FedWatch 付费 API。"""
    _lock_source(args, ("auto", "yf"))
    rows, meta, src = run_chain([(lambda *a, **k: yf.bars(*a, **k), yf.NAME)],
                                "ZQ=F", "1d", None, None, args.limit, True)
    if not rows:
        raise RuntimeError("yfinance 无 ZQ=F（30 天联邦基金期货）")
    last = rows[0]
    price = last.get("close")
    if price is None:
        price = last.get("adj_close")
    if price is None:
        raise RuntimeError("ZQ=F 无收盘价")
    implied = 100.0 - float(price)
    out = {
        "date": last.get("date"),
        "zq_price": float(price),
        "implied_rate": round(implied, 4),
        "contract": "ZQ=F",
        "note": "implied = 100 - ZQ=F close；不是 CME FedWatch 付费概率",
    }
    try:
        tgt_rows, _sid = fred.series("DFEDTARU", limit=1)
        target = tgt_rows[0]["value"] if tgt_rows else None
    except Exception:
        target = None
    if target is not None:
        gap = implied - float(target)
        out["target_upper"] = float(target)
        out["gap_to_target"] = round(gap, 4)
        if gap >= 0:
            out["approx_p_hike_25bp"] = round(min(1.0, gap / 0.25), 4)
            out["approx_p_cut_25bp"] = 0.0
        else:
            out["approx_p_cut_25bp"] = round(min(1.0, -gap / 0.25), 4)
            out["approx_p_hike_25bp"] = 0.0
    _finish([out], "ZQ=F", src, args.format, args.output)


def cmd_options(args):
    _lock_source(args, ("auto", "yf"))
    rows, meta, src = run_chain([(lambda *a, **k: yf.options(*a, **k), yf.NAME)],
                                args.symbol, args.expiry, args.kind, args.limit)
    _finish(rows, meta, src, args.format, args.output,
            ["expiry", "kind", "contractSymbol", "strike", "lastPrice", "bid", "ask",
             "volume", "openInterest", "impliedVolatility", "inTheMoney"])


def cmd_dividends(args):
    _lock_source(args, ("auto", "yf", "fmp"))
    if args.source == "auto":
        chain = [
            (lambda *a, **k: fmp.dividends(*a, **k), fmp.NAME),
            (lambda *a, **k: yf.dividends(*a, **k), yf.NAME),
        ]
    elif args.source == "fmp":
        chain = [(lambda *a, **k: fmp.dividends(*a, **k), fmp.NAME)]
    else:
        chain = [(lambda *a, **k: yf.dividends(*a, **k), yf.NAME)]
    rows, meta, src = run_chain(chain, args.symbol, args.limit)
    _finish(rows, meta, src, args.format, args.output, ["date", "amount"])


def cmd_splits(args):
    _lock_source(args, ("auto", "yf", "fmp"))
    if args.source == "auto":
        chain = [
            (lambda *a, **k: fmp.splits(*a, **k), fmp.NAME),
            (lambda *a, **k: yf.splits(*a, **k), yf.NAME),
        ]
    elif args.source == "fmp":
        chain = [(lambda *a, **k: fmp.splits(*a, **k), fmp.NAME)]
    else:
        chain = [(lambda *a, **k: yf.splits(*a, **k), yf.NAME)]
    rows, meta, src = run_chain(chain, args.symbol, args.limit)
    _finish(rows, meta, src, args.format, args.output, ["date", "ratio"])


def cmd_earnings(args):
    if args.calendar:
        _lock_source(args, ("auto", "fmp"))
        rows, meta, src = run_chain([(lambda *a, **k: fmp.earnings_calendar(*a, **k), fmp.NAME)],
                                    args.frm, args.to, args.symbol, args.limit)
        _finish(rows, meta, src, args.format, args.output,
                ["symbol", "date", "eps_estimated", "eps_actual", "revenue_estimated", "revenue_actual"])
    else:
        if not args.symbol:
            raise SystemExit("[错误] earnings 需要股票代码；全市场日历请加 --calendar")
        _lock_source(args, ("auto", "yf", "fmp"))
        if args.source == "auto":
            chain = [
                (lambda *a, **k: fmp.earnings_dates(*a, **k), fmp.NAME),
                (lambda *a, **k: yf.earnings_dates(*a, **k), yf.NAME),
            ]
        elif args.source == "fmp":
            chain = [(lambda *a, **k: fmp.earnings_dates(*a, **k), fmp.NAME)]
        else:
            chain = [(lambda *a, **k: yf.earnings_dates(*a, **k), yf.NAME)]
        rows, meta, src = run_chain(chain, args.symbol, args.limit)
        _finish(rows, meta, src, args.format, args.output,
                ["date", "eps_estimate", "reported_eps", "surprise_pct"])


def cmd_holders(args):
    _lock_source(args, ("auto", "yf"))
    rows, meta, src = run_chain([(lambda *a, **k: yf.holders(*a, **k), yf.NAME)], args.symbol)
    _finish(rows, meta, src, args.format, args.output,
            ["date_reported", "holder", "shares", "value", "pct_held", "pct_change"])


def cmd_executives(args):
    _lock_source(args, ("auto", "fmp"))
    rows, meta, src = run_chain([(lambda *a, **k: fmp.executives(*a, **k), fmp.NAME)], args.symbol)
    _finish(rows, meta, src, args.format, args.output,
            ["title", "name", "pay", "gender", "year_born", "title_since", "active"])


def cmd_peers(args):
    _lock_source(args, ("auto", "fmp"))
    rows, meta, src = run_chain([(lambda *a, **k: fmp.peers(*a, **k), fmp.NAME)], args.symbol)
    _finish(rows, meta, src, args.format, args.output,
            ["symbol", "company_name", "price", "market_cap"])


def cmd_fx(args):
    _lock_source(args, ("auto", "twelve"))
    rows, meta, src = run_chain([(lambda *a, **k: td.fx(*a, **k), td.NAME)], args.pair)
    _finish(rows, meta, src, args.format, args.output, ["pair", "rate", "timestamp"])


def cmd_start(args):
    _lock_source(args, ("auto", "twelve"))
    rows, meta, src = run_chain([(lambda *a, **k: td.earliest(*a, **k), td.NAME)], args.symbol)
    _finish(rows, meta, src, args.format, args.output, ["symbol", "earliest_date", "unix_time"])


def cmd_fund(args):
    """美国公募基金/ETF 档案。Yahoo 有费率/晨星；FMP 免费档只有 profile。"""
    _lock_source(args, ("auto", "yf", "fmp"))
    if args.source == "auto":
        chain = [
            (lambda *a, **k: fmp.fund(*a, **k), fmp.NAME),
            (lambda *a, **k: yf.fund(*a, **k), yf.NAME),
        ]
    elif args.source == "fmp":
        chain = [(lambda *a, **k: fmp.fund(*a, **k), fmp.NAME)]
    else:
        chain = [(lambda *a, **k: yf.fund(*a, **k), yf.NAME)]
    rows, meta, src = run_chain(chain, args.symbol)
    _finish(rows, meta, src, args.format, args.output,
            ["symbol", "name", "type", "fund_family", "category", "total_assets", "expense_ratio",
             "net_expense_ratio", "turnover", "inception", "ytd_return", "3y_return", "5y_return",
             "10y_return", "morningstar_rating", "morningstar_risk", "currency", "exchange"])


def cmd_holdings(args):
    """基金/ETF 完整持仓（DealCharts·SEC N-PORT，免费无key）"""
    _lock_source(args, ("auto",))
    rows, meta, src = run_chain([(lambda *a, **k: dc.holdings(*a, **k), dc.NAME)],
                                args.query, args.limit)
    _finish(rows, meta, src, args.format, args.output,
            ["rank", "issuer_name", "title", "isin", "value_usd", "pct_val", "units", "asset_cat", "inv_country"])


def cmd_fund_search(args):
    """按名称/关键词搜索美国基金/ETF（DealCharts）"""
    _lock_source(args, ("auto",))
    rows, meta, src = run_chain([(lambda *a, **k: dc.search(*a, **k), dc.NAME)],
                                args.query, args.limit)
    _finish(rows, meta, src, args.format, args.output,
            ["key", "name", "asof", "facts_url"])


def cmd_filings(args):
    _lock_source(args, ("auto", "sec"))
    rows, meta, src = run_chain([(lambda *a, **k: sec.list_filings(*a, **k), sec.NAME)],
                                args.symbol, args.type, args.limit)
    _finish(rows, meta, src, args.format, args.output,
            ["form", "filing_date", "report_date", "accession", "document", "url"])


def cmd_insider(args):
    _lock_source(args, ("auto", "sec"))
    rows, meta, src = run_chain([(lambda *a, **k: sec.insider(*a, **k), sec.NAME)],
                                args.symbol, args.limit)
    _finish(rows, meta, src, args.format, args.output,
            ["owner", "transaction_date", "transaction_code", "security", "kind",
             "shares", "price", "acquired_disposed", "shares_after", "filing_date"])


def cmd_holdings13f(args):
    _lock_source(args, ("auto", "sec"))
    rows, meta, src = run_chain([(lambda *a, **k: sec.holdings13f(*a, **k), sec.NAME)],
                                args.cik, args.limit)
    _finish(rows, meta, src, args.format, args.output,
            ["name_of_issuer", "title_of_class", "cusip", "value_1000usd", "shares", "put_call", "discretion"])


def cmd_news(args):
    _lock_source(args, ("auto", "yf", "finnhub"))
    market = not args.symbol
    if market and args.source == "yf":
        raise SystemExit("[错误] 大盘新闻只支持 Finnhub；个股新闻才可用 --source yf")
    if args.source == "yf":
        chain = [(lambda *a, **k: yf.news(*a, **k), yf.NAME)]
        rows, meta, src = run_chain(chain, args.symbol, args.limit)
    elif market or args.source == "finnhub":
        chain = [(lambda *a, **k: finnhub.news(*a, **k), finnhub.NAME)]
        rows, meta, src = run_chain(chain, args.symbol, args.limit, args.category)
    else:
        chain = [
            (lambda *a, **k: finnhub.news(*a, **k), finnhub.NAME),
            (lambda *a, **k: yf.news(*a, **k), yf.NAME),
        ]
        rows, meta, src = run_chain(chain, args.symbol, args.limit)
    _finish(rows, meta, src, args.format, args.output,
            ["title", "publisher", "published_utc", "url", "summary", "category", "related"])


def cmd_recommendations(args):
    _lock_source(args, ("auto", "finnhub"))
    rows, meta, src = run_chain(
        [(lambda *a, **k: finnhub.recommendations(*a, **k), finnhub.NAME)],
        args.symbol, args.limit,
    )
    _finish(rows, meta, src, args.format, args.output,
            ["symbol", "period", "strong_buy", "buy", "hold", "sell", "strong_sell"])


def cmd_ipo(args):
    _lock_source(args, ("auto", "finnhub"))
    rows, meta, src = run_chain(
        [(lambda *a, **k: finnhub.ipo_calendar(*a, **k), finnhub.NAME)],
        args.frm, args.to, args.limit,
    )
    _finish(rows, meta, src, args.format, args.output,
            ["date", "symbol", "name", "exchange", "status", "price", "number_of_shares", "total_shares_value"])


def cmd_market_status(args):
    _lock_source(args, ("auto", "finnhub"))
    if args.holiday:
        rows, meta, src = run_chain(
            [(lambda *a, **k: finnhub.market_holiday(*a, **k), finnhub.NAME)],
            args.exchange, args.limit,
        )
        _finish(rows, meta, src, args.format, args.output,
                ["exchange", "event", "date", "trading_hour"])
        return
    rows, meta, src = run_chain(
        [(lambda *a, **k: finnhub.market_status(*a, **k), finnhub.NAME)],
        args.exchange,
    )
    _finish(rows, meta, src, args.format, args.output,
            ["exchange", "timezone", "is_open", "session", "holiday", "datetime_utc"])


def cmd_macro(args):
    src = getattr(args, "source", "auto")
    if src in ("auto", "fred"):
        _lock_source(args, ("auto", "fred"))
        rows, meta, src = run_chain([(lambda *a, **k: fred.series(*a, **k), fred.NAME)],
                                    args.series, args.start, args.end, args.limit, args.units)
        _finish(rows, meta, src, args.format, args.output, ["date", "value"])
        return
    if src == "imf":
        _lock_source(args, ("imf",))
        rows, meta = imf_weo.weo(args.series, args.country, args.limit, args.start)
        _finish(rows, meta, imf_weo.NAME, args.format, args.output,
                ["date", "value", "country", "indicator", "freq"])
        return
    if src == "oecd":
        _lock_source(args, ("oecd",))
        rows, meta = oecd.outlook(args.series, args.country, args.limit, args.start)
        _finish(rows, meta, oecd.NAME, args.format, args.output,
                ["date", "value", "country", "indicator", "freq"])
        return
    if src == "eurostat":
        _lock_source(args, ("eurostat",))
        rows, meta = eurostat.series(args.series, args.geo, args.limit)
        _finish(rows, meta, eurostat.NAME, args.format, args.output,
                ["date", "value", "geo", "dataset", "unit"])
        return
    raise SystemExit(f"[错误] macro 不支持 --source {src}（可用: auto, fred, imf, oecd, eurostat）")


def cmd_yields(args):
    """美国财政部日度收益率曲线（1M–30Y）。不是 FRED DGS10。"""
    _lock_source(args, ("auto", "treasury"))
    rows, meta, src = run_chain(
        [(lambda *a, **k: treasury.yield_curve(*a, **k), treasury.NAME)],
        args.year, args.limit,
    )
    _finish(rows, meta, src, args.format, args.output,
            ["date", "m1", "m1_5", "m2", "m3", "m4", "m6", "y1", "y2", "y3",
             "y5", "y7", "y10", "y20", "y30", "t10y2y"])


def cmd_commodity(args):
    if args.list or not args.symbol:
        if not args.list and not args.symbol:
            raise SystemExit("[错误] 指定商品别名，或 commodity --list 看期货/现货目录")
        rows = cc.list_rows()
        print("✔ 本次数据来源: catalog（本技能商品目录，不是行情）", file=sys.stderr)
        common.write_records(rows, fmt=args.format, output=args.output, columns=[
            "alias", "name", "group", "kind", "default", "yf", "td", "fmp", "fred", "sina", "venue", "unit", "note",
        ], source="catalog", meta={"query": "commodity_catalog"})
        return

    _lock_source(args, ("auto", "yf", "twelve", "fmp", "fred", "sina"))
    alias = cc.resolve(args.symbol)
    item = cc.spec(alias)
    kind = cc.kind_of(item, args.kind)
    leg = cc.leg(item, kind)
    if not cc.has_source(leg, "auto"):
        raise SystemExit(cc.missing_msg(item, kind))
    if not cc.has_source(leg, args.source):
        raise SystemExit(f"[错误] {item['name']} {kind} 不支持 --source {args.source}")

    pairs = cc.chain_tickers(leg, args.source)
    chain = []
    for src, ticker in pairs:
        if src == "yf":
            chain.append((lambda *a, t=ticker, **k: yf.bars(
                t, args.interval, args.start, args.end, args.limit, True), yf.NAME))
        elif src == "td":
            chain.append((lambda *a, t=ticker, **k: td.bars(
                t, args.interval, args.start, args.end, args.limit), td.NAME))
        elif src == "fmp":
            chain.append((lambda *a, t=ticker, **k: fmp.bars(
                t, args.interval, args.start, args.end, args.limit), fmp.NAME))
        elif src == "fred":
            chain.append((lambda *a, t=ticker, **k: fred.commodity_bars(
                t, args.start, args.end, args.limit), fred.NAME))
        elif src == "sina":
            if kind == "sge":
                chain.append((lambda *a, t=ticker, **k: sina.sge_bars(
                    t, args.interval, args.start, args.end, args.limit), sina.NAME))
            else:
                chain.append((lambda *a, t=ticker, **k: sina.futures_bars(
                    t, args.interval, args.start, args.end, args.limit), sina.NAME))
    rows, resolved, src = run_chain(chain)
    unit_key = {"futures": "unit_fut", "spot": "unit_spot", "sge": "unit_sge"}[kind]
    query = {
        "alias": alias,
        "name": item["name"],
        "kind": kind,
        "venue": (leg or {}).get("venue"),
        "unit": item.get(unit_key),
        "note": (leg or {}).get("note"),
        "resolved": resolved,
    }
    _finish(rows, query, src, args.format, args.output,
            ["date", "open", "high", "low", "close", "adj_close", "volume"])


def cmd_kr_list(args):
    """韩股全市场清单（Naver Finance，免 key）"""
    _lock_source(args, ("auto", "naver"))
    end_type = None if args.type == "all" else args.type
    rows, meta, src = run_chain(
        [(lambda *a, **k: naver.market_list(*a, **k), naver.NAME)],
        args.market, end_type, args.limit,
    )
    _finish(rows, meta, src, args.format, args.output,
            ["item_code", "stock_name", "market", "close_price", "change", "change_percent",
             "volume", "trading_value_million_krw", "market_value_eok_krw", "stock_end_type"])


def cmd_search(args):
    _lock_source(args, ("auto", "twelve", "yf", "fmp"))
    chain = []
    if args.source in ("auto", "twelve"):
        chain.append((lambda *a, **k: td.search(*a, **k), td.NAME))
    if args.source in ("auto", "fmp"):
        chain.append((lambda *a, **k: fmp.search(*a, **k), fmp.NAME))
    if args.source in ("auto", "yf"):
        chain.append((lambda *a, **k: yf.search(*a, **k), yf.NAME))
    rows, meta, src = run_chain(chain, args.query, args.limit)
    _finish(rows, meta, src, args.format, args.output,
            ["symbol", "name", "exchange", "type", "country", "currency"])


# 可配置的 API key（config.txt 键名使用环境变量名）
KEY_NAMES = {
    "twelve_data_key": "TWELVEDATA_API_KEY",
    "fmp_key": "FMP_API_KEY",
    "fred_key": "FRED_API_KEY",
    "finnhub_key": "FINNHUB_API_KEY",
}


def cmd_sources(args):
    print("数据源健康检查：\n")
    checks = [
        ("yfinance (无key)", yf.AVAILABLE, "pip install yfinance pandas" if not yf.AVAILABLE else None),
        ("Twelve Data (demo/真实key)", None, None),
        ("FMP (需免费key)", fmp._key() is not None, "config set fmp_key <key>"),
        ("SEC EDGAR (官方无key)", None, None),
        ("FRED (需免费key；指数/汇价/能源现货日收盘)", fred._key() is not None, None),
        ("Finnhub (新闻/推荐/IPO/估值/开盘，需免费key)", finnhub._key() is not None, "config set finnhub_key <key>"),
        ("IMF WEO (无key)", None, None),
        ("OECD EO (无key)", None, None),
        ("Eurostat (无key)", None, None),
        ("US Treasury 收益率曲线 (无key)", None, None),
        ("新浪外盘 / 上金所 (无key；黄金白银期货与 Au99.99)", None, None),
        ("Naver Finance 韩股 (无key；6位代码/KOSPI/KOSDAQ)", None, None),
    ]
    for name, ok, hint in checks:
        if ok is None:
            print(f"  {name}: 待实际调用时验证（在线）")
        elif ok:
            print(f"  {name}: ✅ 可用")
        else:
            print(f"  {name}: ❌ 不可用 —— {hint or '需配置 key'}")

    cfg = common.load_config()
    print("\nKey 配置状态（配置文件: config.txt）：")
    for short, env in KEY_NAMES.items():
        v = cfg.get(env, "")
        if v:
            print(f"  {env}: ✅ 已配置（{v[:4]}****{v[-4:] if len(v) > 8 else ''}）")
        else:
            hint = {"twelve_data_key": "未配置（用 demo，仅 AAPL 可用）",
                    "fmp_key": "未配置（财务/个股行情 auto 首选 FMP 会失败）",
                    "fred_key": "未配置（macro 与指数/汇价 bars 不可用）",
                    "finnhub_key": "未配置（news/recommendations/ipo/market-status 不可用）"}[short]
            print(f"  {env}: ❌ {hint}")
    print("\nFRED 行情（bars/quote 在 auto 下直接走 FRED，仅日收盘）：")
    for row in fred.market_catalog():
        print(f"  {row['series']:12} {row['name']}")
    print("\n配置方式：gmd.py config set <twelve_data_key|fmp_key|fred_key|finnhub_key> <key>，")
    print("或直接编辑 config.txt（每行 KEY=VALUE）。申请步骤见 references/api_key_guide.md")


def cmd_config(args):
    cfg = common.load_config()
    if args.action == "show":
        for short, env in KEY_NAMES.items():
            v = cfg.get(env, "")
            print(f"  {env}（{short}）: {'✅ 已配置' if v else '未配置'}")
        print(f"  配置文件: {common.CONFIG_PATH}")
        return
    if args.action == "set":
        if not args.value or args.name not in KEY_NAMES:
            raise SystemExit("用法: gmd.py config set <twelve_data_key|fmp_key|fred_key|finnhub_key> <key>")
        env = KEY_NAMES[args.name]
        cfg[env] = args.value.strip()
        common.save_config(cfg)
        print(f"✅ 已保存 {env} 到 {common.CONFIG_PATH}")


# ---------------------------------------------------------------- 路由解析
def build_parser():
    p = argparse.ArgumentParser(description="Global Market Data — 美股/商品/宏观/新闻 多源聚合 CLI",
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="提示：--format csv/excel 需 --output 指定文件；--source 可强制指定数据源")
    sub = p.add_subparsers(dest="command", required=True)

    def add_out(sp):
        sp.add_argument("--format", choices=["json", "csv", "excel"], default="json")
        sp.add_argument("--output", default=None)
        sp.add_argument("--source", choices=["auto", "yf", "twelve", "fmp", "sec", "fred", "imf", "oecd", "eurostat", "finnhub", "treasury", "sina", "naver"], default="auto",
                        help="强制指定数据源；该命令不支持的源会报错")

    sp = sub.add_parser("bars", help="日K/分钟线：指数走 FRED；个股 ETF 走 Twelve Data → FMP → yfinance")
    sp.add_argument("symbol")
    sp.add_argument("--interval", default="1d", help="1d/1wk/1mo/1h/15m/5m/1m")
    sp.add_argument("--start", default=None, help="YYYY-MM-DD")
    sp.add_argument("--end", default=None, help="YYYY-MM-DD")
    sp.add_argument("--limit", type=int, default=None)
    sp.add_argument("--unadjusted", action="store_true", help="不复权（默认复权）")
    add_out(sp)
    sp.set_defaults(func=cmd_bars)

    sp = sub.add_parser("quote", help="最新报价：指数走 FRED；个股 ETF 走 Twelve Data → FMP → yfinance")
    sp.add_argument("symbol")
    add_out(sp)
    sp.set_defaults(func=cmd_quote)

    sp = sub.add_parser("indicators", help="技术指标（Twelve Data，100+ 种服务器端计算）")
    sp.add_argument("symbol")
    sp.add_argument("--type", default="RSI", help="如 RSI/MACD/SMA/EMA/BBANDS；gmd.py indicators AAPL --type list 查看全部")
    sp.add_argument("--interval", default="1d")
    sp.add_argument("--period", type=int, default=14, help="指标周期（如 RSI=14）")
    sp.add_argument("--limit", type=int, default=30)
    add_out(sp)
    sp.set_defaults(func=cmd_indicators)

    sp = sub.add_parser("financials", help="财务三表（FMP → SEC companyfacts → yfinance）")
    sp.add_argument("symbol")
    sp.add_argument("--statement", choices=["income", "balance", "cash"], default="income")
    sp.add_argument("--period", choices=["annual", "quarterly"], default="annual")
    sp.add_argument("--limit", type=int, default=5)
    add_out(sp)
    sp.set_defaults(func=cmd_financials)

    sp = sub.add_parser("estimates", help="分析师一致预期（FMP，免费档年度）")
    sp.add_argument("symbol")
    sp.add_argument("--period", choices=["annual", "quarterly"], default="annual")
    sp.add_argument("--limit", type=int, default=10)
    add_out(sp)
    sp.set_defaults(func=cmd_estimates)

    sp = sub.add_parser("consensus", help="Yahoo 一致预期/上修下修/目标价（不是 FactSet）")
    sp.add_argument("symbol")
    sp.add_argument("--kind", default="estimate",
                    help="estimate/revenue/trend/revisions/growth/targets/recommendations")
    add_out(sp)
    sp.set_defaults(func=cmd_consensus)

    sp = sub.add_parser("fedwatch", help="ZQ=F 联邦基金期货隐含利率（不是 CME 付费 FedWatch）")
    sp.add_argument("--limit", type=int, default=5)
    add_out(sp)
    sp.set_defaults(func=cmd_fedwatch)

    sp = sub.add_parser("options", help="期权链（yfinance，按到期日）")
    sp.add_argument("symbol")
    sp.add_argument("--expiry", default=None, help="到期日 YYYY-MM-DD；缺省用最近到期日")
    sp.add_argument("--kind", choices=["calls", "puts"], default="calls")
    sp.add_argument("--limit", type=int, default=30)
    add_out(sp)
    sp.set_defaults(func=cmd_options)

    sp = sub.add_parser("dividends", help="分红历史（FMP → yfinance）")
    sp.add_argument("symbol")
    sp.add_argument("--limit", type=int, default=20)
    add_out(sp)
    sp.set_defaults(func=cmd_dividends)

    sp = sub.add_parser("splits", help="拆股历史（FMP → yfinance）")
    sp.add_argument("symbol")
    sp.add_argument("--limit", type=int, default=20)
    add_out(sp)
    sp.set_defaults(func=cmd_splits)

    sp = sub.add_parser("earnings", help="盈利：个股历史 FMP→yfinance；--calendar 未来日历 FMP")
    sp.add_argument("symbol", nargs="?", default=None, help="个股代码（--calendar 模式下可省略）")
    sp.add_argument("--calendar", action="store_true", help="全市场/单只 未来盈利日历（FMP）")
    sp.add_argument("--frm", default=None, help="日历起始日 YYYY-MM-DD（默认今天）")
    sp.add_argument("--to", default=None, help="日历结束日 YYYY-MM-DD")
    sp.add_argument("--limit", type=int, default=30)
    add_out(sp)
    sp.set_defaults(func=cmd_earnings)

    sp = sub.add_parser("holders", help="机构持仓 TOP10（仅 yfinance；免费档无其他源）")
    sp.add_argument("symbol")
    add_out(sp)
    sp.set_defaults(func=cmd_holders)

    sp = sub.add_parser("executives", help="公司高管（FMP）")
    sp.add_argument("symbol")
    add_out(sp)
    sp.set_defaults(func=cmd_executives)

    sp = sub.add_parser("peers", help="可比公司（FMP）")
    sp.add_argument("symbol")
    add_out(sp)
    sp.set_defaults(func=cmd_peers)

    sp = sub.add_parser("fx", help="汇率现价（Twelve Data，如 USD/CNY）")
    sp.add_argument("pair", help="货币对，如 USD/CNY、EUR/USD")
    add_out(sp)
    sp.set_defaults(func=cmd_fx)

    sp = sub.add_parser("start", help="数据起始日（Twelve Data 免费端点）")
    sp.add_argument("symbol")
    add_out(sp)
    sp.set_defaults(func=cmd_start)

    sp = sub.add_parser("overview", help="公司概况：FMP → Twelve Data → yfinance → Finnhub")
    sp.add_argument("symbol")
    add_out(sp)
    sp.set_defaults(func=cmd_overview)

    sp = sub.add_parser("fund", help="美国公募基金/ETF 档案（FMP profile → yfinance 费率晨星）")
    sp.add_argument("symbol", help="基金代码如 VFINX/FUSEX，或 ETF 如 SPY/QQQ")
    add_out(sp)
    sp.set_defaults(func=cmd_fund)

    sp = sub.add_parser("holdings", help="基金/ETF 完整持仓（DealCharts·SEC N-PORT，免费无key）")
    sp.add_argument("query", help="基金名称/关键词（非 ticker），如 ishares semiconductor / vanguard total stock")
    sp.add_argument("--limit", type=int, default=20)
    add_out(sp)
    sp.set_defaults(func=cmd_holdings)

    sp = sub.add_parser("fund_search", help="按名称搜索美国基金/ETF（DealCharts）")
    sp.add_argument("query", help="关键词，如 vanguard total / ishares semiconductor")
    sp.add_argument("--limit", type=int, default=8)
    add_out(sp)
    sp.set_defaults(func=cmd_fund_search)

    sp = sub.add_parser("filings", help="SEC 公司文件列表（官方，无key）")
    sp.add_argument("symbol")
    sp.add_argument("--type", default=None, help="10-K/10-Q/8-K/4/DEF 14A/SC 13D/SC 13G/S-1/13F-HR")
    sp.add_argument("--limit", type=int, default=10)
    add_out(sp)
    sp.set_defaults(func=cmd_filings)

    sp = sub.add_parser("insider", help="公司内部人 Form 4 交易（SEC 官方，无key）")
    sp.add_argument("symbol")
    sp.add_argument("--limit", type=int, default=10)
    add_out(sp)
    sp.set_defaults(func=cmd_insider)

    sp = sub.add_parser("holdings13f", help="机构 13F-HR 持仓（SEC 官方，按机构 CIK）")
    sp.add_argument("cik", help="机构 CIK 数字，如伯克希尔 1067983")
    sp.add_argument("--limit", type=int, default=20)
    add_out(sp)
    sp.set_defaults(func=cmd_holdings13f)

    sp = sub.add_parser("news", help="新闻：个股 Finnhub→yfinance；不带代码为大盘新闻（仅 Finnhub）")
    sp.add_argument("symbol", nargs="?", default=None, help="个股代码；省略则拉大盘新闻")
    sp.add_argument("--limit", type=int, default=10)
    sp.add_argument("--category", default=None, choices=["general", "forex", "crypto", "merger"],
                    help="仅大盘新闻，默认 general")
    add_out(sp)
    sp.set_defaults(func=cmd_news)

    sp = sub.add_parser("recommendations", help="分析师推荐趋势（Finnhub strongBuy~strongSell 月度计数）")
    sp.add_argument("symbol")
    sp.add_argument("--limit", type=int, default=12)
    add_out(sp)
    sp.set_defaults(func=cmd_recommendations)

    sp = sub.add_parser("ipo", help="IPO 日历（Finnhub，默认近 30 天至未来 30 天）")
    sp.add_argument("--frm", default=None, help="起始日 YYYY-MM-DD")
    sp.add_argument("--to", default=None, help="结束日 YYYY-MM-DD")
    sp.add_argument("--limit", type=int, default=30)
    add_out(sp)
    sp.set_defaults(func=cmd_ipo)

    sp = sub.add_parser("market-status", help="美股开盘状态 / 休市日历（Finnhub）")
    sp.add_argument("--exchange", default="US", help="交易所代码，默认 US")
    sp.add_argument("--holiday", action="store_true", help="拉休市日历而不是当前开盘状态")
    sp.add_argument("--limit", type=int, default=20, help="仅 --holiday")
    add_out(sp)
    sp.set_defaults(func=cmd_market_status)

    sp = sub.add_parser("macro", help="宏观：FRED / IMF WEO / OECD EO / Eurostat")
    sp.add_argument("series", help="FRED: GDP/CPI/...；IMF/OECD: gdp/inflation/unrate；Eurostat: gdp/hicp/unrate")
    sp.add_argument("--start", default=None)
    sp.add_argument("--end", default=None)
    sp.add_argument("--limit", type=int, default=24)
    sp.add_argument("--units", default=None, help="仅 FRED：pch/chg/pc1")
    sp.add_argument("--country", default="USA", help="IMF/OECD 三位 ISO，如 USA/DEU/CHN")
    sp.add_argument("--geo", default="EA", help="Eurostat 地区，如 EA/DE/FR")
    add_out(sp)
    sp.set_defaults(func=cmd_macro)

    sp = sub.add_parser("yields", help="美国财政部日度收益率曲线 1M–30Y（官方 CSV，无 key）")
    sp.add_argument("--year", type=int, default=None, help="日历年，默认当年")
    sp.add_argument("--limit", type=int, default=10, help="最近 N 个交易日")
    add_out(sp)
    sp.set_defaults(func=cmd_yields)

    sp = sub.add_parser("commodity", help="商品期货/现货行情（--list 看目录；期货与现货不混用）")
    sp.add_argument("symbol", nargs="?", default=None, help="gold/wti/brent/copper/wheat...；--list 可不填")
    sp.add_argument("--kind", choices=["auto", "futures", "spot", "sge"], default="auto",
                    help="auto=该品种默认口径；sge=上金所 Au99.99（仅黄金）；不跨腿降级")
    sp.add_argument("--list", action="store_true", help="列出已封装品种与期货/现货源")
    sp.add_argument("--interval", default="1d")
    sp.add_argument("--start", default=None)
    sp.add_argument("--end", default=None)
    sp.add_argument("--limit", type=int, default=None)
    add_out(sp)
    sp.set_defaults(func=cmd_commodity)

    sp = sub.add_parser("kr-list", help="韩股全市场清单（Naver Finance，KOSPI/KOSDAQ 翻页）")
    sp.add_argument("--market", default="KOSPI", choices=["KOSPI", "KOSDAQ"], help="市场，默认 KOSPI")
    sp.add_argument("--type", default="stock", choices=["stock", "etf", "etn", "all"],
                    help="品种类型，默认 stock（普通股）")
    sp.add_argument("--limit", type=int, default=None, help="返回条数上限")
    add_out(sp)
    sp.set_defaults(func=cmd_kr_list)

    sp = sub.add_parser("search", help="代码搜索（Twelve Data → FMP → yfinance）")
    sp.add_argument("query")
    sp.add_argument("--limit", type=int, default=10)
    add_out(sp)
    sp.set_defaults(func=cmd_search)

    sp = sub.add_parser("sources", help="数据源健康检查")
    sp.set_defaults(func=cmd_sources)

    sp = sub.add_parser("config", help="Key 配置")
    sp.add_argument("action", choices=["set", "show"])
    sp.add_argument("name", nargs="?", default=None, help="twelve_data_key | fmp_key | fred_key | finnhub_key")
    sp.add_argument("value", nargs="?", default=None)
    sp.set_defaults(func=cmd_config)

    return p


def main():
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
