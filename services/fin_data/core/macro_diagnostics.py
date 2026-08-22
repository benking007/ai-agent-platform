# -*- coding: utf-8 -*-
"""宏观看板阶段 3：规则引擎诊断（无 LLM）。

评分 / 美林时钟 / 问题标签 / 数据异动 / 政策快讯解读。
分位窗口样本 < 30 一律 score=null + note，不伪造。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from core.macro_store import (
    _as_date,
    _as_float,
    ingest_fred_one,
    latest_map,
    read_series,
    recently_touched,
)

log = logging.getLogger("fin-data.macro-diagnostics")

BJ_TZ = timezone(timedelta(hours=8))
MIN_SAMPLES = 30
REPORT_DIR = Path(__file__).resolve().parents[1] / "reports"

GDP_NOMINAL_SPEC = ("gdp_nominal", "GDP", "q", "raw", "十亿", True)

# (indicator, invert) invert=True：高分位视为更紧/更差，分数 = 100-分位
DIM_SPECS: dict[str, dict[str, list[tuple[str, bool]]]] = {
    "us": {
        "growth": [
            ("gdp_qoq_ann", False),
            ("gdp_yoy", False),
            ("industrial_prod_yoy", False),
            ("ism_mfg", False),
            ("retail_sales_mom", False),
        ],
        "inflation": [
            ("cpi_yoy", False),
            ("core_pce_yoy", False),
            ("pce_yoy", False),
        ],
        "employment": [
            ("unemp_rate", True),
            ("nfp", False),
            ("labor_force_part", False),
        ],
        "money": [
            ("nfci", True),
            ("hy_spread", True),
            ("ig_spread", True),
            ("ffr_target", True),
        ],
        "external": [
            ("trade_balance", False),
            ("dxy", True),
            ("dxy_fred", True),
        ],
    },
    "cn": {
        "growth": [
            ("gdp_yoy", False),
            ("iavg_yoy", False),
            ("retail_yoy", False),
            ("fai_yoy", False),
            ("pmi", False),
        ],
        "inflation": [
            ("cpi_yoy", False),
            ("ppi_yoy", False),
        ],
        "employment": [],
        "money": [
            ("m2_yoy", False),
            ("m1_yoy", False),
            ("sf_yoy", False),
        ],
        "external": [
            ("export_yoy", False),
            ("import_yoy", False),
            ("usdcny", True),
        ],
    },
}

DIM_LABELS = {
    "growth": "增长",
    "inflation": "通胀",
    "employment": "就业",
    "money": "货币信用",
    "external": "外部",
}

PRIMARY_GROWTH = {
    "us": ("us_macro_monthly", ("gdp_qoq_ann", "gdp_yoy", "ism_mfg", "industrial_prod_yoy")),
    "cn": ("cn_macro_monthly", ("gdp_yoy", "iavg_yoy", "pmi", "retail_yoy")),
}
PRIMARY_INFLATION = {
    "us": ("us_macro_monthly", ("core_pce_yoy", "cpi_yoy", "pce_yoy")),
    "cn": ("cn_macro_monthly", ("cpi_yoy", "ppi_yoy")),
}

QUADRANT_TEXT = {
    "复苏": "当前处于复苏象限：增长回暖、通胀回落",
    "过热": "当前处于过热象限：增长上行、通胀升温",
    "滞胀": "当前处于滞胀象限：增长放缓、通胀仍高",
    "衰退": "当前处于衰退象限：增长放缓、通胀回落",
}

# kind: pp=绝对点差, pct=相对前值百分比
ATTR_THRESHOLDS: dict[str, tuple[str, float, str]] = {
    "cpi_yoy": ("pp", 0.3, "CPI 月变动超 0.3pp"),
    "core_cpi_yoy": ("pp", 0.3, "核心CPI 月变动超 0.3pp"),
    "pce_yoy": ("pp", 0.3, "PCE 月变动超 0.3pp"),
    "core_pce_yoy": ("pp", 0.3, "核心PCE 月变动超 0.3pp"),
    "ppi_yoy": ("pp", 0.3, "PPI 月变动超 0.3pp"),
    "nfp": ("pct", 0.30, "非农变动相对前值超 30%"),
    "vix": ("pct", 0.15, "VIX 单日变动超 15%"),
    "unemp_rate": ("pp", 0.2, "失业率月变动超 0.2pp"),
    "hy_spread": ("pp", 0.15, "HY利差变动超 0.15pp"),
    "ig_spread": ("pp", 0.15, "IG利差变动超 0.15pp"),
    "nfci": ("pp", 0.10, "NFCI 变动超 0.10"),
    "t10y2y": ("pp", 0.15, "10Y-2Y 变动超 0.15pp"),
    "t10y3m": ("pp", 0.15, "10Y-3M 变动超 0.15pp"),
    "ism_mfg": ("pp", 2.0, "ISM 变动超 2"),
    "pmi": ("pp", 1.5, "PMI 变动超 1.5"),
    "gdp_yoy": ("pp", 0.3, "GDP同比变动超 0.3pp"),
    "gdp_qoq_ann": ("pp", 0.5, "GDP环比折年变动超 0.5pp"),
    "m1_yoy": ("pp", 0.4, "M1同比变动超 0.4pp"),
    "m2_yoy": ("pp", 0.4, "M2同比变动超 0.4pp"),
    "sf_yoy": ("pp", 0.3, "社融同比变动超 0.3pp"),
    "iavg_yoy": ("pp", 0.5, "工业增加值同比变动超 0.5pp"),
    "retail_yoy": ("pp", 0.5, "社零同比变动超 0.5pp"),
    "retail_sales_mom": ("pp", 0.4, "零售环比变动超 0.4pp"),
    "sp500": ("pct", 0.03, "标普单日变动超 3%"),
    "nasdaq": ("pct", 0.03, "纳指单日变动超 3%"),
    "hs300": ("pct", 0.03, "沪深300单日变动超 3%"),
    "dxy": ("pct", 0.015, "DXY 单日变动超 1.5%"),
    "dxy_fred": ("pct", 0.015, "广义美元指数单日变动超 1.5%"),
    "ffr_target": ("pp", 0.25, "联邦基金利率变动超 0.25pp"),
    "export_yoy": ("pp", 2.0, "出口同比变动超 2pp"),
    "import_yoy": ("pp", 2.0, "进口同比变动超 2pp"),
}

INDICATOR_NEWS_KEYS: dict[str, tuple[str, ...]] = {
    "cpi_yoy": ("CPI", "通胀", "物价"),
    "core_cpi_yoy": ("CPI", "核心通胀", "通胀"),
    "pce_yoy": ("PCE", "个人消费支出", "通胀"),
    "core_pce_yoy": ("PCE", "核心PCE", "通胀"),
    "ppi_yoy": ("PPI", "生产者物价", "工业品价格"),
    "nfp": ("非农", "非农就业", "就业人数"),
    "unemp_rate": ("失业率", "失业金"),
    "vix": ("VIX", "恐慌指数"),
    "hy_spread": ("高收益债", "垃圾债", "HY利差", "信用利差"),
    "nfci": ("金融条件", "NFCI"),
    "t10y2y": ("收益率曲线", "倒挂", "10年期美债"),
    "gdp_yoy": ("GDP", "国内生产总值"),
    "gdp_qoq_ann": ("GDP", "国内生产总值"),
    "pmi": ("PMI", "采购经理"),
    "ism_mfg": ("ISM", "制造业PMI"),
    "m2_yoy": ("M2", "广义货币"),
    "ffr_target": ("联邦基金利率", "美联储利率"),
    "sp500": ("标普500", "标普"),
    "hs300": ("沪深300",),
    "dxy": ("美元指数", "DXY"),
    "dxy_fred": ("美元指数", "DXY"),
    "export_yoy": ("出口", "外贸"),
    "import_yoy": ("进口", "外贸"),
    "retail_sales_mom": ("零售销售", "零售额"),
}

POLICY_KEYS = (
    "美联储", "FOMC", "鲍威尔", "降息", "加息", "降准", "MLF", "逆回购",
    "央行", "财政部", "财政", "国债", "关税", "贸易战", "政策利率", "LPR",
)
POLICY_EXCLUDE = ("金银花", "基金定投")
POLICY_BULL = {
    "超预期宽松": 2, "降准": 2, "降息": 2, "宽松": 2, "转鸽": 2,
    "稳增长": 2, "刺激": 1, "利好": 2, "净投放": 2,
}
POLICY_BEAR = {
    "加息": 2, "缩表": 2, "鹰派": 2, "收紧": 2, "关税": 1,
    "贸易摩擦": 2, "财政紧缩": 2, "利空": 2, "推迟降息": 2,
}

LABELS = {
    "gdp_yoy": "GDP同比",
    "gdp_qoq_ann": "GDP环比折年",
    "cpi_yoy": "CPI同比",
    "core_pce_yoy": "核心PCE同比",
    "ppi_yoy": "PPI同比",
    "nfp": "非农变动",
    "unemp_rate": "失业率",
    "vix": "VIX",
    "hy_spread": "HY利差",
    "nfci": "NFCI",
    "t10y2y": "10Y-2Y",
    "pmi": "官方制造业PMI",
    "ism_mfg": "ISM制造业",
    "m2_yoy": "M2同比",
    "ffr_target": "联邦基金利率",
    "retail_sales_mom": "零售销售环比",
    "pce_yoy": "PCE同比",
}


def _table(country: str) -> str:
    return "cn_macro_monthly" if country == "cn" else "us_macro_monthly"


def _now() -> datetime:
    return datetime.now(BJ_TZ).replace(tzinfo=None)


def percentile_window(table: str, indicator: str) -> dict[str, Any]:
    """3 年优先、否则 1 年；样本 < 30 返回 percentile=None。"""
    pts = read_series(table, indicator, limit=1200)
    if not pts:
        return {
            "indicator": indicator,
            "percentile": None,
            "n": 0,
            "value": None,
            "window": None,
            "note": "库空",
        }
    latest = pts[-1]
    latest_d = _as_date(latest.get("date"))
    cur = _as_float(latest.get("value"))
    if latest_d is None or cur is None:
        return {
            "indicator": indicator,
            "percentile": None,
            "n": 0,
            "value": cur,
            "window": None,
            "note": "日期或取值无效",
        }

    def _window(days: int, name: str) -> tuple[list[float], str]:
        cutoff = latest_d - timedelta(days=days)
        vals = [
            float(p["value"])
            for p in pts
            if p.get("value") is not None and (_as_date(p.get("date")) or date.min) >= cutoff
        ]
        return vals, name

    vals, wname = _window(365 * 3, "3年")
    if len(vals) < MIN_SAMPLES:
        vals, wname = _window(365, "1年")
    if len(vals) < MIN_SAMPLES:
        return {
            "indicator": indicator,
            "percentile": None,
            "n": len(vals),
            "value": cur,
            "date": latest.get("date"),
            "window": wname,
            "note": f"样本不足 n={len(vals)}，需≥{MIN_SAMPLES}",
        }
    below = sum(1 for v in vals if v <= cur)
    pct = round(100.0 * below / len(vals), 1)
    return {
        "indicator": indicator,
        "percentile": pct,
        "n": len(vals),
        "value": cur,
        "date": latest.get("date"),
        "unit": latest.get("unit") or "",
        "window": wname,
        "note": f"{wname}分位 n={len(vals)}，{latest.get('date')}",
    }


def _avg(xs: list[float]) -> float | None:
    if not xs:
        return None
    return round(sum(xs) / len(xs), 1)


def _series_delta(table: str, indicator: str, lag: int = 1) -> dict[str, Any]:
    pts = read_series(table, indicator, limit=36)
    if len(pts) <= lag:
        return {"indicator": indicator, "delta": None, "cur": None, "prev": None, "note": "样本不足"}
    cur = _as_float(pts[-1].get("value"))
    prev = _as_float(pts[-(lag + 1)].get("value"))
    if cur is None or prev is None:
        return {"indicator": indicator, "delta": None, "cur": cur, "prev": prev, "note": "无有效值"}
    return {
        "indicator": indicator,
        "delta": round(cur - prev, 4),
        "cur": cur,
        "prev": prev,
        "cur_date": pts[-1].get("date"),
        "prev_date": pts[-(lag + 1)].get("date"),
        "note": "",
    }


def _pick_primary(country: str, kind: str) -> dict[str, Any] | None:
    mapping = PRIMARY_GROWTH if kind == "growth" else PRIMARY_INFLATION
    table, names = mapping[country]
    for name in names:
        dlt = _series_delta(table, name, lag=1)
        if dlt.get("delta") is not None:
            dlt["label"] = LABELS.get(name, name)
            return dlt
    return None


def _quadrant(growth_up: bool | None, infl_up: bool | None) -> str | None:
    if growth_up is None or infl_up is None:
        return None
    if growth_up and not infl_up:
        return "复苏"
    if growth_up and infl_up:
        return "过热"
    if (not growth_up) and infl_up:
        return "滞胀"
    return "衰退"


def _matrix_for(country: str) -> dict[str, Any]:
    g = _pick_primary(country, "growth")
    i = _pick_primary(country, "inflation")
    g_up = None if not g or g.get("delta") is None else g["delta"] > 0
    i_up = None if not i or i.get("delta") is None else i["delta"] > 0
    quad = _quadrant(g_up, i_up)
    if quad is None:
        missing = []
        if g is None:
            missing.append("增长主指标")
        if i is None:
            missing.append("通胀主指标")
        return {
            "country": country,
            "quadrant": None,
            "level": None,
            "growth_dir": None,
            "inflation_dir": None,
            "growth_delta": None,
            "inflation_delta": None,
            "text": None,
            "note": "无法定位：" + "、".join(missing) if missing else "主指标变动缺失",
        }
    g_word = "回暖" if g_up else "放缓"
    i_word = "升温" if i_up else "回落"
    return {
        "country": country,
        "quadrant": quad,
        "level": quad,
        "growth_dir": "up" if g_up else "down",
        "inflation_dir": "up" if i_up else "down",
        "growth_delta": g.get("delta") if g else None,
        "inflation_delta": i.get("delta") if i else None,
        "growth_indicator": (g or {}).get("indicator"),
        "inflation_indicator": (i or {}).get("indicator"),
        "text": QUADRANT_TEXT[quad],
        "note": (
            f"{'美国' if country == 'us' else '中国'}增长"
            f"{(g or {}).get('label') or ''} {g_word}（Δ{g.get('delta'):+.2f}），"
            f"通胀{(i or {}).get('label') or ''} {i_word}（Δ{i.get('delta'):+.2f}）"
        ),
    }


def _dimension_score(country: str, dim: str) -> dict[str, Any]:
    table = _table(country)
    specs = DIM_SPECS.get(country, {}).get(dim) or []
    if not specs:
        return {
            "dimension": dim,
            "label": DIM_LABELS.get(dim, dim),
            "score": None,
            "n_ok": 0,
            "components": [],
            "note": "该维度无入库序列" if country == "cn" and dim == "employment" else "无指标配置",
        }
    comps: list[dict[str, Any]] = []
    scores: list[float] = []
    for indicator, invert in specs:
        pack = percentile_window(table, indicator)
        raw = pack.get("percentile")
        scored = None
        if raw is not None:
            scored = round(100.0 - raw, 1) if invert else raw
            scores.append(scored)
        comps.append(
            {
                "indicator": indicator,
                "label": LABELS.get(indicator, indicator),
                "percentile": raw,
                "score": scored,
                "invert": invert,
                "n": pack.get("n"),
                "window": pack.get("window"),
                "value": pack.get("value"),
                "date": pack.get("date"),
                "note": pack.get("note"),
            }
        )
    return {
        "dimension": dim,
        "label": DIM_LABELS.get(dim, dim),
        "score": _avg(scores),
        "n_ok": len(scores),
        "components": comps,
        "note": (
            f"{len(scores)}/{len(specs)} 项达 {MIN_SAMPLES} 样本"
            if scores
            else f"样本不足，需≥{MIN_SAMPLES}"
        ),
    }


def score_country(country: str) -> dict[str, Any]:
    dims = ["growth", "inflation", "employment", "money", "external"]
    dim_packs = {d: _dimension_score(country, d) for d in dims}
    dim_scores = {d: dim_packs[d].get("score") for d in dims}
    overall = _avg([v for v in dim_scores.values() if v is not None])
    matrix = _matrix_for(country)
    radar = {
        "indicators": [DIM_LABELS[d] for d in dims],
        "values": [dim_scores[d] for d in dims],
        "keys": dims,
    }
    notes = [p["note"] for p in dim_packs.values() if p.get("score") is None]
    if matrix.get("note"):
        notes.append(matrix["note"])
    return {
        "country": country,
        "score": overall,
        "level": matrix.get("level"),
        "dimension_scores": dim_scores,
        "dimensions": dim_packs,
        "radar": radar,
        "matrix": matrix,
        "notes": notes,
        "note": "；".join(notes) if notes else f"{MIN_SAMPLES} 样本分位",
    }


def _ensure_gdp_nominal() -> list[dict[str, Any]]:
    pts = read_series("us_macro_monthly", "gdp_nominal", limit=8)
    if pts:
        return pts
    try:
        ingest_fred_one(GDP_NOMINAL_SPEC)
    except Exception as exc:  # noqa: BLE001
        log.warning("gdp_nominal ingest fail err=%s", exc)
        return []
    return read_series("us_macro_monthly", "gdp_nominal", limit=8)


def us_deficit_ratio() -> dict[str, Any]:
    """TTM 联邦赤字 / 最新名义 GDP（FRED GDP 为季调年化，十亿美元）。"""
    deficit_pts = read_series("us_macro_monthly", "fiscal_deficit", limit=16)
    if len(deficit_pts) < 12:
        return {"ratio": None, "note": f"赤字月序不足 n={len(deficit_pts)}，需≥12"}
    ttm = 0.0
    for p in deficit_pts[-12:]:
        v = _as_float(p.get("value"))
        if v is None:
            return {"ratio": None, "note": "近 12 个月赤字有空值"}
        ttm += v
    # 负值=赤字；单位百万美元
    deficit_mil = -ttm if ttm < 0 else 0.0
    gdp_pts = _ensure_gdp_nominal()
    if not gdp_pts:
        return {
            "ratio": None,
            "ttm_deficit_mil": deficit_mil,
            "note": "名义GDP未入库，赤字率无法计算",
        }
    gdp = _as_float(gdp_pts[-1].get("value"))
    if gdp is None or gdp <= 0:
        return {"ratio": None, "note": "名义GDP无效"}
    # GDP 十亿美元 → 百万美元 = *1000
    ratio = round(deficit_mil / (gdp * 1000.0) * 100.0, 2)
    return {
        "ratio": ratio,
        "ttm_deficit_mil": deficit_mil,
        "gdp_bn": gdp,
        "gdp_date": gdp_pts[-1].get("date"),
        "note": f"TTM赤字/名义GDP={ratio}%（GDP {gdp_pts[-1].get('date')}）",
    }


def build_problem_tags(
    cn: dict[str, dict[str, Any]],
    us: dict[str, dict[str, Any]],
) -> list[str]:
    tags: list[str] = []

    def _v(mmap: dict[str, dict[str, Any]], key: str) -> float | None:
        return (mmap.get(key) or {}).get("value")

    cn_ppi = _v(cn, "ppi_yoy")
    cn_cpi = _v(cn, "cpi_yoy")
    if cn_ppi is not None and cn_ppi < 0:
        tags.append("通缩压力")
    if cn_cpi is not None and cn_cpi < 1:
        tags.append("内需不足")

    us_core_pce = _v(us, "core_pce_yoy")
    if us_core_pce is not None and us_core_pce > 2.5:
        tags.append("美国通胀韧性")

    us_t10y2y = _v(us, "t10y2y")
    us_t10y3m = _v(us, "t10y3m")
    if (us_t10y2y is not None and us_t10y2y < 0) or (us_t10y3m is not None and us_t10y3m < 0):
        tags.append("曲线倒挂")

    us_unemp = _series_delta("us_macro_monthly", "unemp_rate", lag=12)
    if us_unemp.get("delta") is not None and us_unemp["delta"] > 0:
        tags.append("就业降温")
    unemp3 = _series_delta("us_macro_monthly", "unemp_rate", lag=3)
    if unemp3.get("delta") is not None and unemp3["delta"] > 0.3:
        tags.append("失业3月上行")

    us_ffr = _v(us, "ffr_target")
    if us_ffr is not None and us_ffr >= 4.0:
        tags.append("利率高位")

    cn_m1 = _v(cn, "m1_yoy")
    if cn_m1 is not None and cn_m1 < 0:
        tags.append("资金活化不足")

    us_deficit = _v(us, "fiscal_deficit")
    if us_deficit is not None and us_deficit < 0:
        tags.append("美国财政赤字")
    ratio = us_deficit_ratio()
    if ratio.get("ratio") is not None and ratio["ratio"] > 5.0:
        tags.append("美国赤字率>5%")

    cn_house = _v(cn, "house_inv_yoy")
    if cn_house is not None and cn_house < 0:
        tags.append("房地产拖累")

    nfci = _v(us, "nfci")
    if nfci is not None and nfci > 0:
        tags.append("金融条件收紧")

    hy = percentile_window("us_macro_monthly", "hy_spread")
    if hy.get("percentile") is not None and hy["percentile"] > 80:
        tags.append("HY利差高分位")

    # 保序去重
    uniq: list[str] = []
    for t in tags:
        if t not in uniq:
            uniq.append(t)
    return uniq


def build_summary(
    cn: dict[str, dict[str, Any]],
    us: dict[str, dict[str, Any]],
    tags: list[str],
    matrix: dict[str, Any] | None = None,
) -> str:
    bits: list[str] = []
    mx = matrix or {}
    cn_mx = (mx.get("cn") or {}) if isinstance(mx, dict) else {}
    us_mx = (mx.get("us") or {}) if isinstance(mx, dict) else {}
    if cn_mx.get("text"):
        bits.append("中国" + str(cn_mx["text"]).replace("当前处于", "处"))
    if us_mx.get("text"):
        bits.append("美国" + str(us_mx["text"]).replace("当前处于", "处"))

    def _v(mmap: dict[str, dict[str, Any]], key: str) -> float | None:
        return (mmap.get(key) or {}).get("value")

    cn_gdp = _v(cn, "gdp_yoy")
    cn_cpi = _v(cn, "cpi_yoy")
    cn_ppi = _v(cn, "ppi_yoy")
    us_gdp = _v(us, "gdp_qoq_ann")
    us_cpi = _v(us, "cpi_yoy")
    if cn_gdp is not None:
        bits.append(f"中国GDP同比{cn_gdp:.1f}%")
    if cn_cpi is not None and cn_ppi is not None:
        bits.append(f"CPI/PPI{cn_cpi:.1f}%/{cn_ppi:.1f}%")
    if us_gdp is not None:
        bits.append(f"美国GDP环比折年{us_gdp:.1f}%")
    if us_cpi is not None:
        bits.append(f"美CPI{us_cpi:.1f}%")
    head = "；".join(bits) if bits else "中美核心宏观数据暂缺"
    tag_txt = "标签：" + "、".join(tags) if tags else "未触发问题标签"
    text = (
        f"{head}。{tag_txt}。"
        "口径：中国未季调、美国季调。规则引擎生成，仅供研究参考，不构成投资建议。"
    )
    if len(text) > 220:
        text = text[:220]
    return text


def diagnose_all() -> dict[str, Any]:
    cn = latest_map("cn_macro_monthly")
    us = latest_map("us_macro_monthly")
    us_diag = score_country("us")
    cn_diag = score_country("cn")
    tags = build_problem_tags(cn, us)
    matrix = {"us": us_diag.get("matrix"), "cn": cn_diag.get("matrix")}
    summary = build_summary(cn, us, tags, matrix)
    combined_vals = [v for v in (us_diag.get("score"), cn_diag.get("score")) if v is not None]
    combined_level = us_diag.get("level") or cn_diag.get("level")
    radar_us = us_diag.get("radar") or {}
    radar_cn = cn_diag.get("radar") or {}
    return {
        "us": us_diag,
        "cn": cn_diag,
        "score": _avg(combined_vals),
        "level": combined_level,
        "dimension_scores": {
            "us": us_diag.get("dimension_scores"),
            "cn": cn_diag.get("dimension_scores"),
        },
        "radar": {"us": radar_us, "cn": radar_cn},
        "matrix": matrix,
        "tags": tags,
        "summary": summary,
        "deficit_ratio": us_deficit_ratio(),
    }


def _breach(indicator: str, cur: float, prev: float) -> tuple[bool, float, float, str] | None:
    spec = ATTR_THRESHOLDS.get(indicator)
    if not spec:
        return None
    kind, thr, note = spec
    change = cur - prev
    if kind == "pct":
        if prev == 0:
            return None
        rel = abs(change / prev)
        return (rel > thr, change, rel, note)
    return (abs(change) > thr, change, change, note)


def _match_news(item: dict[str, Any], keys: tuple[str, ...]) -> bool:
    text = f"{item.get('title') or ''}{item.get('summary') or ''}"
    return any(k in text for k in keys if k)


def fetch_global_news(limit: int = 50) -> list[dict[str, Any]]:
    """同步拉东财 7×24；失败返回空列表，不伪造。"""
    try:
        import asyncio

        from composite_routes._fetchers import fetch_json

        async def _go() -> dict[str, Any]:
            return await fetch_json("/api/v1/aspd/news/global", {"limit": limit, "page_size": limit})

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop and loop.is_running():
            # 已在事件循环内：用线程开新 loop，避免套娃
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                raw = pool.submit(lambda: asyncio.run(_go())).result(timeout=20)
        else:
            raw = asyncio.run(_go())
        records = (raw or {}).get("records") or []
        return [r for r in records if isinstance(r, dict)]
    except Exception as exc:  # noqa: BLE001
        log.warning("macro news fetch fail err=%s", exc)
        return []


def interpret_policy_news(records: list[dict[str, Any]], top: int = 5) -> list[dict[str, Any]]:
    """政策快讯规则打分（利多/利空），无 LLM。"""
    bull = sorted(POLICY_BULL.items(), key=lambda x: len(x[0]), reverse=True)
    bear = sorted(POLICY_BEAR.items(), key=lambda x: len(x[0]), reverse=True)
    out: list[dict[str, Any]] = []
    for rec in records:
        title = str(rec.get("title") or "")
        summary = str(rec.get("summary") or "")
        text = title + summary
        if any(k in text for k in POLICY_EXCLUDE):
            continue
        if not any(k in text for k in POLICY_KEYS):
            continue
        score = 0
        matched: list[str] = []

        def _apply(field: str, weight: int) -> None:
            nonlocal score
            used: list[tuple[int, int]] = []
            for term, pts in bull + [(t, -p) for t, p in bear]:
                start = 0
                while True:
                    idx = field.find(term, start)
                    if idx < 0:
                        break
                    end = idx + len(term)
                    if any(not (end <= a or idx >= b) for a, b in used):
                        start = idx + 1
                        continue
                    used.append((idx, end))
                    score += pts * weight
                    if term not in matched:
                        matched.append(term)
                    start = end

        _apply(title, 2)
        _apply(summary, 1)
        if score > 0:
            verdict = "利多"
        elif score < 0:
            verdict = "利空"
        else:
            verdict = "中性"
        out.append(
            {
                "title": title,
                "summary": summary,
                "time": rec.get("time") or "",
                "score": score,
                "verdict": verdict,
                "matched_terms": matched,
            }
        )
    out.sort(key=lambda it: abs(int(it.get("score") or 0)), reverse=True)
    return out[:top]


def scan_attribution(days: int = 7, news_records: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    days = max(1, min(int(days), 31))
    items: list[dict[str, Any]] = []
    notes: list[str] = []
    news = news_records if news_records is not None else fetch_global_news(50)
    for country, table in (("us", "us_macro_monthly"), ("cn", "cn_macro_monthly")):
        touched = recently_touched(table, days)
        if not touched:
            notes.append(f"{country} 近{days}日无 collected/reported 更新")
            continue
        for row in touched:
            indicator = row["indicator"]
            if indicator not in ATTR_THRESHOLDS:
                continue
            pts = read_series(table, indicator, limit=8)
            if len(pts) < 2:
                continue
            cur = _as_float(pts[-1].get("value"))
            prev = _as_float(pts[-2].get("value"))
            if cur is None or prev is None:
                continue
            hit = _breach(indicator, cur, prev)
            if not hit or not hit[0]:
                continue
            _ok, change, magnitude, thr_note = hit
            keys = INDICATOR_NEWS_KEYS.get(indicator, ())
            related = []
            for rec in news:
                if keys and _match_news(rec, keys):
                    related.append(
                        {
                            "title": rec.get("title") or "",
                            "summary": rec.get("summary") or "",
                            "time": rec.get("time") or "",
                        }
                    )
                if len(related) >= 3:
                    break
            items.append(
                {
                    "country": country,
                    "indicator": indicator,
                    "label": LABELS.get(indicator, indicator),
                    "value": cur,
                    "prev": prev,
                    "change": round(change, 4),
                    "magnitude": round(float(magnitude), 4),
                    "threshold": ATTR_THRESHOLDS[indicator][1],
                    "kind": ATTR_THRESHOLDS[indicator][0],
                    "date": pts[-1].get("date"),
                    "prev_date": pts[-2].get("date"),
                    "unit": pts[-1].get("unit") or "",
                    "note": thr_note,
                    "news": related,
                    "collected_at": row.get("collected_at"),
                }
            )
    items.sort(key=lambda it: abs(float(it.get("change") or 0)), reverse=True)
    if not items:
        notes.append(f"近{days}日无超阈值异动")
    return {
        "success": True,
        "kind": "attribution",
        "days": days,
        "items": items,
        "count": len(items),
        "notes": notes,
        "note": "；".join(notes) if notes else f"近{days}日异动 {len(items)} 项，阈值见 note",
    }


def latest_brief() -> dict[str, Any]:
    if not REPORT_DIR.is_dir():
        return {"available": False, "url": None, "note": "reports 目录不存在"}
    files = sorted(REPORT_DIR.glob("macro_brief_*.md"))
    if not files:
        return {"available": False, "url": None, "note": "简报尚未生成"}
    path = files[-1]
    name = path.name
    compact = name.replace("macro_brief_", "").replace(".md", "")
    return {
        "available": True,
        "date": compact,
        "filename": name,
        "url": f"/static/findata/reports/{name}",
        "bytes": path.stat().st_size,
        "note": f"最新简报 {name}",
    }
