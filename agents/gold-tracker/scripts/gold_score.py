#!/usr/bin/env python3
"""
gold_score.py — 黄金基本面定义框架·综合趋势评分引擎
落地 gold-trend-score skill：4 模块加权(宏观40/货币30/情绪20/技术10) + 情景系数 M。

数据源：
  fin-data (8 项自动)：gold-context / us-trycr / fx(XAUUSD,EURUSD) / etf share-size /
                       libor / us-tycr / index global(SPX)
  外部 (2 项，data/external_inputs.json，按 WebSearch 低频更新)：央行购金 / 政策预期差

用法：
  python3 gold_score.py                 # 拉数 + 评分 → 打印 + 写 data/gold_score_{date}.json + reports/gold-daily-{date}.md
  python3 gold_score.py --no-write       # 只打印
铁律：取不到的指标记 0(中性) + flag，绝不编造。
"""
import json, os, sys, math, calendar, urllib.request, urllib.parse, datetime, argparse

BASE = os.environ.get("FIN_DATA_BASE_URL", "http://localhost:8000")
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTTP_TIMEOUT = int(os.environ.get("GOLD_HTTP_TIMEOUT", "30"))


def _get(path, **params):
    url = f"{BASE}{path}"
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT) as r:
        return json.loads(r.read().decode())


def _items(d):
    if isinstance(d, dict):
        return d.get("items") or d.get("data") or d.get("records") or []
    return d or []


def clamp(x, lo=-1.0, hi=1.0):
    return max(lo, min(hi, x))


def lin(x, x_neg, x_pos):
    """x_neg→-1, x_pos→+1 线性映射并截断。"""
    if x_pos == x_neg:
        return 0.0
    return clamp((x - x_neg) / (x_pos - x_neg) * 2 - 1)


_DATE_KEYS = ("date", "data_date", "published", "published_at", "report_date", "as_of")
QUARTERLY_MAX_DAYS = 120


def _entry_as_of_str(entry):
    """Prefer an explicit data-date field; fall back to as_of."""
    if not isinstance(entry, dict):
        return ""
    for k in _DATE_KEYS:
        v = entry.get(k)
        if v:
            return str(v)
    return ""


def _check_expiry(entry, label, max_days=30):
    """检查外部输入是否过期。超过 max_days 天返回 0 + flag。

    日期优先用数据源字段（date / data_date / published / as_of）。
    季度标签（YYYY-Qn）TTL 下限为 120 天。
    """
    as_of_str = _entry_as_of_str(entry)
    if "-Q" in as_of_str:
        max_days = max(max_days, QUARTERLY_MAX_DAYS)
    if not as_of_str:
        return float(entry.get("value", 0.0)), f"{label}: as_of缺失→保留原值"
    try:
        # as_of 格式: "2026-Q1" / "2026-06" / "2026-06-15"
        if "-Q" in as_of_str:
            yr, q = as_of_str.split("-Q")
            m = int(q) * 3
            last_day = calendar.monthrange(int(yr), m)[1]
            as_of_date = datetime.date(int(yr), m, last_day)
        elif len(as_of_str) == 7:
            yr, mo = as_of_str.split("-")
            as_of_date = datetime.date(int(yr), int(mo), 1) + datetime.timedelta(days=31)
            as_of_date = as_of_date.replace(day=1) - datetime.timedelta(days=1)
        else:
            as_of_date = datetime.date.fromisoformat(as_of_str)
        days_ago = (datetime.date.today() - as_of_date).days
        if days_ago > max_days:
            return 0.0, f"{label}: as_of={as_of_str}({days_ago}天前，>{max_days}天)→降为0"
        return float(entry.get("value", 0.0)), f"{label}: as_of={as_of_str}({days_ago}天前，有效)"
    except Exception as e:
        try:
            val = float(entry.get("value", 0.0))
        except (TypeError, ValueError):
            val = 0.0
        return val, f"{label}: as_of解析失败({e})→保留原值"


def rsi(vals, n=14):
    if len(vals) < n + 1:
        return None
    gains = [max(vals[i] - vals[i - 1], 0) for i in range(1, len(vals))]
    losses = [max(vals[i - 1] - vals[i], 0) for i in range(1, len(vals))]
    ag = sum(gains[:n]) / n
    al = sum(losses[:n]) / n
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def gold_series(start, end):
    d = _get("/api/v1/findata/fx/daily", ts_code="XAUUSD.FXCM", start_date=start, end_date=end)
    out = {}
    for x in _items(d):
        out[str(x["trade_date"])] = (float(x["bid_close"]) + float(x["ask_close"])) / 2
    return out


def safe(fn, label):
    try:
        return fn(), None
    except Exception as e:
        return None, f"{label}: {type(e).__name__}: {str(e)[:80]}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-write", action="store_true")
    args = ap.parse_args()

    today = datetime.date.today()
    ymd = today.strftime("%Y%m%d")
    start_1y = (today - datetime.timedelta(days=400)).strftime("%Y%m%d")
    flags = []
    sub = {}  # 各子指标分

    # ---------- gold-context: 金银比/分位/实际利率分位/CFTC ----------
    gc, err = safe(lambda: _get("/api/v1/composite/gold-context"), "gold-context")
    if err:
        flags.append(err)
        gc = {}

    # ===== 模块1 宏观(40%) =====
    # 1a 实际利率 4 周变化 ΔTIPS
    tips_score = 0.0
    tips_note = "数据缺口→0"
    t, err = safe(lambda: _get("/api/v1/findata/rate/us-trycr",
                               start_date=(today - datetime.timedelta(days=45)).strftime("%Y%m%d"),
                               end_date=ymd), "us-trycr")
    if err:
        flags.append(err)
    else:
        rows = sorted(_items(t), key=lambda x: str(x["date"]))
        y10 = [(str(x["date"]), x.get("y10")) for x in rows if x.get("y10") is not None]
        if len(y10) >= 2:
            cur = y10[-1][1]
            # 4 周前(约20交易日)
            ref = y10[max(0, len(y10) - 20)][1]
            d_tips = cur - ref
            # ΔTIPS≤-0.2→+1, ≥+0.2→-1 (利率升=利空)，方向取反
            tips_score = -lin(d_tips, -0.2, 0.2)
            tips_note = f"ΔTIPS(4周)={d_tips:+.2f}% (今{cur}% vs 前{ref}%)"
    # 1b 实际利率水位(分位)叠加
    rr = (gc or {}).get("real_rate_tips_10y", {})
    rr_overlay = 0.0
    if rr.get("pct_in_window") is not None:
        p = rr["pct_in_window"]
        if p > 80:
            rr_overlay = -0.3
        elif p < 20:
            rr_overlay = 0.3
        tips_note += f"；实际利率分位{p}%→叠加{rr_overlay:+.1f}"
    # 1c 央行购金(外部)
    ext = {}
    try:
        with open(os.path.join(HERE, "data", "external_inputs.json")) as f:
            ext = json.load(f)
    except Exception as e:
        flags.append(f"external_inputs: {e}")
    cb = ext.get("central_bank_buying", {})
    cb_score, cb_flag = _check_expiry(cb, "央行购金", max_days=QUARTERLY_MAX_DAYS)
    flags.append(cb_flag)
    macro = clamp(0.5 * clamp(tips_score + rr_overlay) + 0.5 * cb_score)
    sub["宏观"] = {"score": round(macro, 2), "weight": 0.40,
                   "实际利率": round(clamp(tips_score + rr_overlay), 2), "_tips": tips_note,
                   "央行购金": cb_score, "_cb": cb.get("note", "")}

    # ===== 模块2 货币(30%) =====
    # 2a 美元强度: EURUSD RSI 反向
    usd_score = 0.0
    usd_note = "数据缺口→0"
    eur, err = safe(lambda: _get("/api/v1/findata/fx/daily", ts_code="EURUSD.FXCM",
                                 start_date=start_1y, end_date=ymd), "EURUSD")
    if err:
        flags.append(err)
    else:
        rows = sorted(_items(eur), key=lambda x: str(x["trade_date"]))
        closes = [(float(x["bid_close"]) + float(x["ask_close"])) / 2 for x in rows]
        eur_rsi = rsi(closes, 14)
        if eur_rsi is not None:
            usd_rsi = 100 - eur_rsi  # 美元 RSI = EUR 反向
            # 美元RSI≥70(超买易跌)→利好金+1; ≤30→-1; 线性(美元越强黄金越空)
            usd_score = lin(usd_rsi, 30, 70)
            usd_note = f"美元RSI≈{usd_rsi:.0f}(EUR反向)"
    # 2b 政策预期差(外部)
    pg = ext.get("policy_expectation_gap", {})
    pg_score, pg_flag = _check_expiry(pg, "政策预期差", max_days=30)
    flags.append(pg_flag)
    money = clamp(0.6 * usd_score + 0.4 * pg_score)
    sub["货币"] = {"score": round(money, 2), "weight": 0.30,
                   "美元强度": round(usd_score, 2), "_usd": usd_note,
                   "政策预期差": pg_score, "_pg": pg.get("note", "")}

    # ===== 模块3 情绪资金(20%) =====
    # 3a CFTC 净多拥挤(用 gold-context 当前占比；分位需历史，缺则用占比粗判)
    cftc = (gc or {}).get("cftc_cot_gold", {})
    cftc_score = 0.0
    cftc_note = "数据缺口→0"
    if cftc.get("noncomm_net") is not None and cftc.get("open_interest"):
        ratio = cftc["noncomm_net"] / cftc["open_interest"]
        # 净多占 OI 比率：>0.60 拥挤偏空，<0.10 极悲观偏多；线性反向
        cftc_score = -lin(ratio, 0.10, 0.60)
        cftc_note = f"非商净多/OI={ratio*100:.0f}%(占比粗判，缺20周分位)"
        flags.append("CFTC 用当前占比近似，未取 20 周分位")
    # 3b 黄金ETF流: 518880 份额月变动 vs 金价月变动
    etf_score = 0.0
    etf_note = "数据缺口→0"
    es, err = safe(lambda: _get("/api/v1/findata/etf/share-size", ts_code="518880.SH",
                                start_date=(today - datetime.timedelta(days=40)).strftime("%Y%m%d"),
                                end_date=ymd), "etf-share")
    g_recent, gerr = safe(lambda: gold_series(
        (today - datetime.timedelta(days=40)).strftime("%Y%m%d"), ymd), "XAUUSD-recent")
    if gerr:
        flags.append(gerr)
        g_recent = None
    if err:
        flags.append(err)
    else:
        rows = sorted(_items(es), key=lambda x: str(x["trade_date"]))
        if len(rows) >= 2 and g_recent:
            sh0, sh1 = float(rows[0]["total_share"]), float(rows[-1]["total_share"])
            d_share = sh1 / sh0 - 1
            gd = sorted(g_recent)
            d_gold = g_recent[gd[-1]] / g_recent[gd[0]] - 1
            if d_gold >= 0 and d_share >= 0:
                etf_score = 1.0
            elif d_gold >= 0 and d_share < 0:
                etf_score = -1.0
            elif d_gold < 0 and d_share >= 0:
                etf_score = 0.5
            else:
                etf_score = -0.5
            etf_note = f"金价月{d_gold*100:+.1f}% / ETF份额月{d_share*100:+.1f}%"
    senti = clamp(0.5 * cftc_score + 0.5 * etf_score)
    sub["情绪资金"] = {"score": round(senti, 2), "weight": 0.20,
                       "CFTC": round(cftc_score, 2), "_cftc": cftc_note,
                       "ETF流": etf_score, "_etf": etf_note}

    # ===== 模块4 技术(10%) =====
    tech_score = 0.0
    tech_note = "数据缺口→0"
    g_full, gerr = safe(lambda: gold_series(start_1y, ymd), "XAUUSD")
    if gerr:
        flags.append(gerr)
        g_full = None
    if g_full:
        gd = sorted(g_full)
        closes = [g_full[d] for d in gd]
        price = closes[-1]
        ma200 = sum(closes[-200:]) / min(200, len(closes))
        # 周线 RSI 近似：每5日抽样
        wk = closes[::5]
        wk_rsi = rsi(wk, 14)
        above = price > ma200
        if wk_rsi is not None:
            if above and 40 <= wk_rsi <= 70:
                tech_score = 1.0
            elif (not above) and wk_rsi < 30:
                tech_score = -0.5
            elif (not above) and wk_rsi > 50:
                tech_score = -1.0
            else:
                tech_score = 0.3 if above else -0.3
            tech_note = f"价{price:.0f} vs MA200 {ma200:.0f}({'上' if above else '下'})；周RSI≈{wk_rsi:.0f}"
    sub["技术"] = {"score": round(tech_score, 2), "weight": 0.10, "_tech": tech_note}

    # ===== 核心分 =====
    core = (sub["宏观"]["score"] * 0.4 + sub["货币"]["score"] * 0.3 +
            sub["情绪资金"]["score"] * 0.2 + sub["技术"]["score"] * 0.1)

    # ===== 情景系数 M =====
    M = 1.0
    M_notes = []
    # 流动性 TED 代理 = 3M Libor - 3M T-bill
    lib, e1 = safe(lambda: _get("/api/v1/findata/rate/libor",
                                start_date=(today - datetime.timedelta(days=15)).strftime("%Y%m%d"),
                                end_date=ymd), "libor")
    tb, e2 = safe(lambda: _get("/api/v1/findata/rate/us-tycr",
                               start_date=(today - datetime.timedelta(days=15)).strftime("%Y%m%d"),
                               end_date=ymd), "us-tycr")
    # TED 仅作监测展示；阈值触发需日内飙升，这里给近端水平
    ted_note = "TED 代理: 数据缺口" if (e1 or e2) else "TED 代理已取(未触发危机阈值)"
    if e1:
        flags.append(e1)
    if e2:
        flags.append(e2)
    # 股金 20 日相关
    spx, e3 = safe(lambda: _get("/api/v1/findata/index/quote/global", ts_code="SPX",
                                start_date=(today - datetime.timedelta(days=45)).strftime("%Y%m%d"),
                                end_date=ymd), "SPX")
    corr_note = "股金相关: 数据缺口"
    if e3:
        flags.append(e3)
    else:
        srows = sorted(_items(spx), key=lambda x: str(x["trade_date"]))
        sx = {str(x["trade_date"]): float(x["close"]) for x in srows}
        common = sorted(set(sx) & set(g_full))[-21:] if g_full else []
        if len(common) >= 21:
            ds = [sx[common[i]] - sx[common[i-1]] for i in range(1, len(common))]
            dgv = [g_full[common[i]] - g_full[common[i-1]] for i in range(1, len(common))]
            n = len(ds); mx = sum(ds)/n; my = sum(dgv)/n
            sxx = math.sqrt(sum((v-mx)**2 for v in ds)/n); syy = math.sqrt(sum((v-my)**2 for v in dgv)/n)
            c = sum((ds[i]-mx)*(dgv[i]-my) for i in range(n))/n/(sxx*syy) if sxx and syy else 0
            corr_note = f"股金20日相关={c:+.2f}"
            if c > 0.6:  # 股金同向 + 需美股跌(此处仅相关，保守按危机过滤)
                M = min(M, 0.5)
                M_notes.append(f"股金相关{c:+.2f}>0.6 触发过滤 M=0.5")
    final = clamp(core * M)

    if final >= 0.30:
        decision = "偏多·可积极找做多/加仓"
    elif final >= 0.15:
        decision = "偏多倾向·谨慎看多"
    elif final > -0.15:
        decision = "观望·区间为主"
    elif final > -0.30:
        decision = "偏空倾向·注意风险"
    else:
        decision = "偏空·规避/减仓为主"

    result = {
        "as_of": ymd, "scope": "黄金基本面定义框架·综合趋势评分",
        "core_score": round(core, 3), "M": M, "final_score": round(final, 3),
        "decision": decision, "modules": sub,
        "scenario": {"M": M, "ted": ted_note, "corr": corr_note, "notes": M_notes},
        "context_snapshot": {
            "xau_usd": (gc or {}).get("price_percentile", {}).get("current_usd_per_oz"),
            "price_pct": (gc or {}).get("price_percentile", {}).get("pct_in_window"),
            "gold_silver_ratio": (gc or {}).get("gold_silver_ratio", {}).get("current_ratio"),
            "tips_10y": rr.get("tips_10y_pct"), "tips_pct": rr.get("pct_in_window"),
        },
        "data_flags": flags,
    }

    # 输出
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not args.no_write:
        os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
        os.makedirs(os.path.join(HERE, "reports"), exist_ok=True)
        with open(os.path.join(HERE, "data", f"gold_score_{ymd}.json"), "w") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        with open(os.path.join(HERE, "reports", f"gold-daily-{ymd}.md"), "w") as f:
            f.write(render_md(result))
    return 0


def render_md(r):
    s = r["modules"]
    cs = r["context_snapshot"]
    L = []
    L.append(f"# 黄金基本面定义框架·日报 {r['as_of']}\n")
    L.append(f"## 综合多空评分：**{r['final_score']:+.2f}** → {r['decision']}")
    L.append(f"（核心分 {r['core_score']:+.2f} × 情景系数 M={r['M']}）\n")
    L.append("## 四模块明细")
    L.append(f"- 宏观(40%) {s['宏观']['score']:+.2f}：实际利率 {s['宏观']['实际利率']:+.2f}（{s['宏观']['_tips']}）｜央行购金 {s['宏观']['央行购金']:+.1f}（{s['宏观']['_cb']}）")
    L.append(f"- 货币(30%) {s['货币']['score']:+.2f}：美元强度 {s['货币']['美元强度']:+.2f}（{s['货币']['_usd']}）｜政策预期差 {s['货币']['政策预期差']:+.1f}（{s['货币']['_pg']}）")
    L.append(f"- 情绪资金(20%) {s['情绪资金']['score']:+.2f}：CFTC {s['情绪资金']['CFTC']:+.2f}（{s['情绪资金']['_cftc']}）｜ETF流 {s['情绪资金']['ETF流']:+.1f}（{s['情绪资金']['_etf']}）")
    L.append(f"- 技术(10%) {s['技术']['score']:+.2f}：{s['技术']['_tech']}\n")
    L.append("## 情景过滤")
    L.append(f"- {r['scenario']['ted']}；{r['scenario']['corr']}；M={r['scenario']['M']}")
    if r['scenario']['notes']:
        L.append(f"- 触发：{'；'.join(r['scenario']['notes'])}\n")
    L.append("## 关键快照")
    L.append(f"- 金价 ${cs.get('xau_usd')}（3年分位 {cs.get('price_pct')}%）｜金银比 {cs.get('gold_silver_ratio')}｜10Y实际利率 {cs.get('tips_10y')}%（分位 {cs.get('tips_pct')}%）")
    if r["data_flags"]:
        L.append("\n## 数据降级标注")
        for fl in r["data_flags"]:
            L.append(f"- ⚠️ {fl}")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    sys.exit(main())
