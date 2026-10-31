#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""海外主要商品期货/现货目录。只收录有免费日度行情的腿；期货与现货不互相顶替。"""

# default: 该品种更常被问到的口径。auto 用这一腿，不会跨腿降级。
# yf/td/fmp/fred 为该腿可用 ticker 或 FRED 序列；无则不要写。

CATALOG = {
    "wti": {
        "name": "WTI 原油",
        "group": "能源",
        "default": "futures",
        "unit_fut": "USD/bbl",
        "unit_spot": "USD/bbl",
        "futures": {"yf": "CL=F", "venue": "NYMEX CL", "note": "近月连续"},
        "spot": {"fred": "DCOILWTICO", "venue": "EIA Cushing 现货（FRED）", "note": "官方日度，不是期货"},
    },
    "brent": {
        "name": "Brent 原油",
        "group": "能源",
        "default": "futures",
        "unit_fut": "USD/bbl",
        "unit_spot": "USD/bbl",
        "futures": {"yf": "BZ=F", "fmp": "BZUSD", "venue": "ICE Brent / FMP BZUSD", "note": "近月连续"},
        "spot": {"fred": "DCOILBRENTEU", "venue": "EIA 欧洲 Brent 现货（FRED）", "note": "官方日度，不要用 BZUSD 顶替"},
    },
    "natgas": {
        "name": "天然气",
        "group": "能源",
        "default": "futures",
        "unit_fut": "USD/MMBtu",
        "unit_spot": "USD/MMBtu",
        "futures": {"yf": "NG=F", "venue": "NYMEX NG", "note": "亨利港期货"},
        "spot": {"fred": "DHHNGSP", "venue": "EIA 亨利港现货（FRED）"},
    },
    "heatingoil": {
        "name": "取暖油",
        "group": "能源",
        "default": "futures",
        "unit_fut": "USD/gal",
        "unit_spot": "USD/gal",
        "futures": {"yf": "HO=F", "venue": "NYMEX HO"},
        "spot": {"fred": "DHOILNYH", "venue": "EIA 纽约港 2 号取暖油现货（FRED）"},
    },
    "gasoline": {
        "name": "汽油",
        "group": "能源",
        "default": "futures",
        "unit_fut": "USD/gal",
        "unit_spot": "USD/gal",
        "futures": {"yf": "RB=F", "venue": "NYMEX RBOB", "note": "RBOB 期货"},
        "spot": {"fred": "DGASUSGULF", "venue": "EIA 美湾常规汽油现货（FRED）", "note": "不是 RBOB 合约本身"},
    },
    "gold": {
        "name": "黄金",
        "group": "贵金属",
        "default": "spot",
        "unit_fut": "USD/oz",
        "unit_spot": "USD/oz",
        "unit_sge": "CNY/g",
        "futures": {"sina": "GC", "venue": "COMEX GC（新浪外盘日K）", "note": "只走新浪，不是 Yahoo GC=F"},
        "spot": {"yf": "XAUUSD=X", "td": "XAU/USD", "fmp": "GCUSD", "venue": "XAUUSD / FMP GCUSD", "note": "LBMA 定盘日度 FRED 已下架"},
        "sge": {"sina": "Au99.99", "venue": "上海黄金交易所 Au99.99", "note": "元/克；数组顺序为开/收/低/高"},
    },
    "silver": {
        "name": "白银",
        "group": "贵金属",
        "default": "spot",
        "unit_fut": "USD/oz",
        "unit_spot": "USD/oz",
        "futures": {"sina": "SI", "venue": "COMEX SI（新浪外盘日K）", "note": "只走新浪，不是 Yahoo SI=F"},
        "spot": {"yf": "XAGUSD=X", "fmp": "SIUSD", "venue": "XAGUSD / FMP SIUSD"},
    },
    "platinum": {
        "name": "铂金",
        "group": "贵金属",
        "default": "futures",
        "unit_fut": "USD/oz",
        "unit_spot": "USD/oz",
        "futures": {"yf": "PL=F", "venue": "NYMEX PL"},
        "spot": {"yf": "XPTUSD=X", "venue": "XPTUSD"},
    },
    "palladium": {
        "name": "钯金",
        "group": "贵金属",
        "default": "futures",
        "unit_fut": "USD/oz",
        "unit_spot": "USD/oz",
        "futures": {"yf": "PA=F", "venue": "NYMEX PA"},
        "spot": {"yf": "XPDUSD=X", "venue": "XPDUSD"},
    },
    "copper": {
        "name": "铜",
        "group": "工业金属",
        "default": "futures",
        "unit_fut": "USD/lb",
        "futures": {"yf": "HG=F", "venue": "COMEX HG", "note": "美铜；不是 LME"},
        "spot": None,
        "spot_gap": "COMEX 铜无免费日度现货；LME cash 未封装。月度官方价用 global-commodity-data prices",
    },
    "aluminum": {
        "name": "铝",
        "group": "工业金属",
        "default": "futures",
        "unit_fut": "USD/t",
        "futures": {"yf": "ALI=F", "venue": "CME 铝", "note": "不是 LME 铝"},
        "spot": None,
        "spot_gap": "LME 铝现货无免费日度源。月度官方价用 global-commodity-data prices",
    },
    "wheat": {
        "name": "软红冬麦",
        "group": "农产品",
        "default": "futures",
        "unit_fut": "USc/bu",
        "futures": {"yf": "ZW=F", "venue": "CBOT SRW"},
        "spot": None,
        "spot_gap": "CBOT 小麦无免费日度现货。美国现货报告用 global-commodity-data usda ams",
    },
    "hrw": {
        "name": "硬红冬麦",
        "group": "农产品",
        "default": "futures",
        "unit_fut": "USc/bu",
        "futures": {"yf": "KE=F", "venue": "KCBT HRW"},
        "spot": None,
        "spot_gap": "无免费日度现货。现货用 global-commodity-data usda ams",
    },
    "corn": {
        "name": "玉米",
        "group": "农产品",
        "default": "futures",
        "unit_fut": "USc/bu",
        "futures": {"yf": "ZC=F", "venue": "CBOT 玉米"},
        "spot": None,
        "spot_gap": "无免费日度现货。现货用 global-commodity-data usda ams",
    },
    "soybean": {
        "name": "大豆",
        "group": "农产品",
        "default": "futures",
        "unit_fut": "USc/bu",
        "futures": {"yf": "ZS=F", "venue": "CBOT 大豆"},
        "spot": None,
        "spot_gap": "无免费日度现货。现货用 global-commodity-data usda ams",
    },
    "soyoil": {
        "name": "豆油",
        "group": "农产品",
        "default": "futures",
        "unit_fut": "USc/lb",
        "futures": {"yf": "ZL=F", "venue": "CBOT 豆油"},
        "spot": None,
        "spot_gap": "无免费日度现货",
    },
    "soymeal": {
        "name": "豆粕",
        "group": "农产品",
        "default": "futures",
        "unit_fut": "USD/st",
        "futures": {"yf": "ZM=F", "venue": "CBOT 豆粕"},
        "spot": None,
        "spot_gap": "无免费日度现货",
    },
    "cotton": {
        "name": "棉花",
        "group": "软商品",
        "default": "futures",
        "unit_fut": "USc/lb",
        "futures": {"yf": "CT=F", "venue": "ICE 棉花 2 号"},
        "spot": None,
        "spot_gap": "无免费日度现货。月度官方价用 global-commodity-data prices",
    },
    "sugar": {
        "name": "原糖",
        "group": "软商品",
        "default": "futures",
        "unit_fut": "USc/lb",
        "futures": {"yf": "SB=F", "venue": "ICE Sugar #11"},
        "spot": None,
        "spot_gap": "无免费日度现货。月度官方价用 global-commodity-data prices",
    },
    "coffee": {
        "name": "咖啡",
        "group": "软商品",
        "default": "futures",
        "unit_fut": "USc/lb",
        "futures": {"yf": "KC=F", "venue": "ICE 阿拉比卡"},
        "spot": None,
        "spot_gap": "无免费日度现货。月度官方价用 global-commodity-data prices",
    },
    "cocoa": {
        "name": "可可",
        "group": "软商品",
        "default": "futures",
        "unit_fut": "USD/t",
        "futures": {"yf": "CC=F", "venue": "ICE 可可"},
        "spot": None,
        "spot_gap": "无免费日度现货。月度官方价用 global-commodity-data prices",
    },
    "cattle": {
        "name": "活牛",
        "group": "畜牧",
        "default": "futures",
        "unit_fut": "USc/lb",
        "futures": {"yf": "LE=F", "venue": "CME Live Cattle"},
        "spot": None,
        "spot_gap": "无免费日度现货",
    },
    "hogs": {
        "name": "瘦肉猪",
        "group": "畜牧",
        "default": "futures",
        "unit_fut": "USc/lb",
        "futures": {"yf": "HE=F", "venue": "CME Lean Hogs"},
        "spot": None,
        "spot_gap": "无免费日度现货",
    },
    "btc": {
        "name": "比特币",
        "group": "加密",
        "default": "spot",
        "unit_spot": "USD",
        "futures": None,
        "futures_gap": "未封装 CME 比特币期货",
        "spot": {"yf": "BTC-USD", "td": "BTC/USD", "fmp": "BTCUSD", "venue": "BTC-USD"},
    },
    "eth": {
        "name": "以太坊",
        "group": "加密",
        "default": "spot",
        "unit_spot": "USD",
        "futures": None,
        "futures_gap": "未封装 ETH 期货",
        "spot": {"yf": "ETH-USD", "td": "ETH/USD", "fmp": "ETHUSD", "venue": "ETH-USD"},
    },
}

ALIASES = {
    "wti": "wti", "crude": "wti", "oil": "wti", "cl": "wti", "原油": "wti",
    "brent": "brent", "bz": "brent", "布伦特": "brent",
    "natgas": "natgas", "ng": "natgas", "hh": "natgas", "天然气": "natgas",
    "heatingoil": "heatingoil", "ho": "heatingoil", "取暖油": "heatingoil",
    "gasoline": "gasoline", "rbob": "gasoline", "rb": "gasoline", "汽油": "gasoline",
    "gold": "gold", "xau": "gold", "xauusd": "gold", "黄金": "gold", "gc": "gold",
    "silver": "silver", "xag": "silver", "xagusd": "silver", "白银": "silver", "si": "silver",
    "platinum": "platinum", "xpt": "platinum", "铂": "platinum", "铂金": "platinum",
    "palladium": "palladium", "xpd": "palladium", "钯": "palladium", "钯金": "palladium",
    "copper": "copper", "hg": "copper", "铜": "copper",
    "aluminum": "aluminum", "ali": "aluminum", "aluminium": "aluminum", "铝": "aluminum",
    "wheat": "wheat", "zw": "wheat", "小麦": "wheat", "srw": "wheat",
    "hrw": "hrw", "ke": "hrw", "硬红冬麦": "hrw",
    "corn": "corn", "zc": "corn", "玉米": "corn",
    "soybean": "soybean", "soy": "soybean", "soybeans": "soybean", "zs": "soybean", "大豆": "soybean",
    "soyoil": "soyoil", "zl": "soyoil", "豆油": "soyoil",
    "soymeal": "soymeal", "zm": "soymeal", "豆粕": "soymeal",
    "cotton": "cotton", "ct": "cotton", "棉花": "cotton",
    "sugar": "sugar", "sb": "sugar", "糖": "sugar", "原糖": "sugar",
    "coffee": "coffee", "kc": "coffee", "咖啡": "coffee",
    "cocoa": "cocoa", "cc": "cocoa", "可可": "cocoa",
    "cattle": "cattle", "le": "cattle", "活牛": "cattle",
    "hogs": "hogs", "he": "hogs", "瘦肉猪": "hogs",
    "btc": "btc", "bitcoin": "btc",
    "eth": "eth", "ethereum": "eth",
}

PROVIDERS = ("fred", "td", "fmp", "yf", "sina")
YAHOO_FUTURES_BLOCK = frozenset({
    "gold", "黄金", "xau", "gc", "gc=f", "silver", "白银", "xag", "si", "si=f",
})


def resolve(symbol):
    raw = str(symbol).strip()
    key = ALIASES.get(raw.lower())
    if key:
        return key
    raise SystemExit(
        f"[错误] 未知商品 {symbol}。用 commodity --list 看目录，或直接 bars CL=F"
    )


def spec(alias):
    return CATALOG[alias]


def kind_of(item, kind):
    if kind in (None, "auto"):
        kind = item["default"]
    allowed = ("futures", "spot", "sge")
    if kind not in allowed:
        raise SystemExit("[错误] --kind 用 auto / futures / spot / sge")
    if kind == "sge" and not item.get("sge"):
        raise SystemExit(f"[错误] {item['name']} 无上金所日K，仅黄金有 Au99.99")
    return kind


def leg(item, kind):
    return item.get(kind)


def has_source(leg_d, source=None):
    if not leg_d:
        return False
    if source and source != "auto":
        src = {"yf": "yf", "twelve": "td", "fmp": "fmp", "fred": "fred", "sina": "sina"}.get(source, source)
        return bool(leg_d.get(src))
    return any(leg_d.get(k) for k in PROVIDERS)


def missing_msg(item, kind):
    gap = item.get(f"{kind}_gap")
    label = {"futures": "期货", "spot": "现货", "sge": "上金所"}.get(kind, kind)
    if gap:
        return f"[错误] {item['name']} 无{label}日度源：{gap}"
    return f"[错误] {item['name']} 无{label}日度免费行情"


def chain_tickers(leg_d, source="auto"):
    """返回 [(provider_key, ticker), ...] provider_key 为 yf|td|fmp|fred|sina。"""
    mapping = [("yf", "yf"), ("twelve", "td"), ("fmp", "fmp"), ("fred", "fred"), ("sina", "sina")]
    if source != "auto":
        src = dict(mapping).get(source, source)
        ticker = (leg_d or {}).get(src)
        if not ticker:
            return []
        return [(src, ticker)]
    out = []
    for key in PROVIDERS:
        if leg_d.get(key):
            out.append((key, leg_d[key]))
    return out


def list_rows():
    rows = []
    for alias, item in CATALOG.items():
        kinds = ["futures", "spot"]
        if item.get("sge"):
            kinds.append("sge")
        for kind in kinds:
            d = item.get(kind)
            unit_key = {"futures": "unit_fut", "spot": "unit_spot", "sge": "unit_sge"}[kind]
            rows.append({
                "alias": alias,
                "name": item["name"],
                "group": item["group"],
                "kind": kind,
                "default": kind == item["default"],
                "yf": (d or {}).get("yf"),
                "td": (d or {}).get("td"),
                "fmp": (d or {}).get("fmp"),
                "fred": (d or {}).get("fred"),
                "sina": (d or {}).get("sina"),
                "venue": (d or {}).get("venue") or item.get(f"{kind}_gap"),
                "unit": item.get(unit_key),
                "note": (d or {}).get("note") or item.get(f"{kind}_gap"),
            })
    return rows


def yahoo_futures_blocked(symbol):
    s = str(symbol).strip().lower().replace(" ", "")
    return s in YAHOO_FUTURES_BLOCK
