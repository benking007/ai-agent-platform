#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全球大宗商品基本面 CLI。只跑本脚本，不换源。"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from providers import bakerhughes as bh_p  # noqa: E402
from providers import bgs as bgs_p  # noqa: E402
from providers import cftc as cftc_p  # noqa: E402
from providers import common  # noqa: E402
from providers import eia as eia_p  # noqa: E402
from providers import faostat as faostat_p  # noqa: E402
from providers import gie as gie_p  # noqa: E402
from providers import gold as gold_p  # noqa: E402
from providers import imf as imf_p  # noqa: E402
from providers import jodi as jodi_p  # noqa: E402
from providers import lme as lme_p  # noqa: E402
from providers import opec as opec_p  # noqa: E402
from providers import pinksheet as pink_p  # noqa: E402
from providers import usda as usda_p  # noqa: E402
common.ensure_utf8()

CATALOG = [
    {"group": "energy", "cmd": "eia weekly-petroleum", "source": "EIA", "key": "EIA_API_KEY", "note": "美国周度石油库存 WPSR"},
    {"group": "energy", "cmd": "eia weekly-gas", "source": "EIA", "key": "EIA_API_KEY", "note": "美国周度天然气库存"},
    {"group": "energy", "cmd": "eia weekly-supply", "source": "EIA", "key": "EIA_API_KEY", "note": "美国周度产量/投料/进出口/SPR/开工率"},
    {"group": "energy", "cmd": "eia refinery", "source": "EIA", "key": "EIA_API_KEY", "note": "PADD 炼厂开工率"},
    {"group": "energy", "cmd": "eia series", "source": "EIA", "key": "EIA_API_KEY", "note": "任意 v2 路由"},
    {"group": "energy", "cmd": "eia steo", "source": "EIA", "key": "EIA_API_KEY", "note": "短期能源展望"},
    {"group": "energy", "cmd": "gie storage", "source": "GIE AGSI", "key": "GIE_API_KEY", "note": "欧洲气库存"},
    {"group": "energy", "cmd": "gie lng", "source": "GIE ALSI", "key": "GIE_API_KEY", "note": "欧洲 LNG 接收站"},
    {"group": "energy", "cmd": "jodi", "source": "JODI-Oil", "key": "", "note": "国际月度石油 CSV"},
    {"group": "energy", "cmd": "rigs", "source": "Baker Hughes", "key": "", "note": "北美周度钻机 NAM Weekly"},
    {"group": "ag", "cmd": "usda psd", "source": "USDA PSD Online", "key": "", "note": "全球农产品供需（整库 CSV）"},
    {"group": "ag", "cmd": "usda nass", "source": "USDA NASS", "key": "USDA_NASS_API_KEY", "note": "美国作物统计"},
    {"group": "ag", "cmd": "faostat", "source": "FAOSTAT Bulk", "key": "", "note": "全球农业整包 ZIP"},
    {"group": "metals", "cmd": "bgs", "source": "BGS", "key": "", "note": "世界矿产产量 1970-2022"},
    {"group": "metals", "cmd": "gold reserves", "source": "IMF IL", "key": "", "note": "官方黄金储备（盎司/吨）"},
    {"group": "metals", "cmd": "gold purchases", "source": "IMF IL", "key": "", "note": "央行购金=储备月度差额"},
    {"group": "metals", "cmd": "gold production", "source": "BGS", "key": "", "note": "黄金矿山产量"},
    {"group": "metals", "cmd": "lme stocks --out", "source": "LME", "key": "", "note": "延迟库存 Excel"},
    {"group": "prices", "cmd": "prices --source pinksheet", "source": "World Bank", "key": "", "note": "月度官方价 Excel"},
    {"group": "prices", "cmd": "prices --source imf", "source": "IMF PCPS", "key": "", "note": "月度官方价"},
    {"group": "prices", "cmd": "prices --source eia", "source": "EIA", "key": "EIA_API_KEY", "note": "WTI/Brent 周现货"},
    {"group": "cot", "cmd": "cot", "source": "CFTC", "key": "", "note": "黄金/白银默认 Legacy；其余默认 Disagg"},
    {"group": "energy", "cmd": "opec momr", "source": "OPEC MOMR Appendix", "key": "", "note": "月报附录表（供需/库存/钻机），不是新闻稿"},
    {"group": "news", "cmd": "opec news", "source": "OPEC Press Releases", "key": "", "note": "官网新闻稿，不是月报"},
]


def _finish(rows, meta, source, fmt, out):
    print(f"本次数据来源: {source}", file=sys.stderr)
    common.write_records(rows, fmt=fmt, output=out, source=source, meta=meta)


def _parse_facets(items):
    facets = {}
    for item in items or []:
        if "=" not in item:
            raise SystemExit(f"[错误] --facet 格式为 key=val，收到 {item}")
        k, _, v = item.partition("=")
        facets.setdefault(k.strip(), []).append(v.strip())
    return facets


def cmd_catalog(args):
    rows = CATALOG
    if args.what and args.what != "all":
        rows = [r for r in CATALOG if r["group"] == args.what]
        if not rows:
            raise SystemExit("[错误] --what 为 energy|ag|metals|prices|cot|news|all")
    _finish(rows, {"what": args.what or "all"}, "catalog", args.format, args.out)


def cmd_sources(_args):
    rows = []
    for env, alias in ((v, k) for k, v in common.KEY_ALIASES.items()):
        key = common.get_key(env)
        rows.append(
            {
                "name": alias,
                "env": env,
                "configured": bool(key),
                "register": common.KEY_HELP.get(env, ""),
            }
        )
    no_key = [
        "jodi",
        "faostat",
        "bgs",
        "cot",
        "prices --source pinksheet",
        "lme stocks",
        "gold reserves",
        "gold purchases",
        "gold production",
        "usda psd",
        "prices --source imf",
        "rigs",
        "opec news",
        "opec momr",
    ]
    _finish(rows, {"no_key_commands": no_key}, "config", "json", None)


def cmd_config(args):
    if args.config_cmd == "show" or args.config_cmd is None:
        cmd_sources(args)
        return
    if args.config_cmd != "set":
        raise SystemExit("[错误] config 子命令为 set|show")
    env = common.KEY_ALIASES.get(args.name)
    if not env:
        raise SystemExit(f"[错误] 未知配置名 {args.name}。可用: {', '.join(common.KEY_ALIASES)}")
    cfg = common.load_config()
    cfg[env] = args.value.strip()
    common.save_config(cfg)
    print(f"已写入 {env}")


def cmd_eia(args):
    sub = args.eia_cmd
    if sub == "weekly-petroleum":
        rows, meta = eia_p.weekly_petroleum(args.product, args.limit)
    elif sub == "weekly-gas":
        rows, meta = eia_p.weekly_gas(args.limit)
    elif sub == "series":
        if not args.route:
            raise SystemExit("[错误] eia series 必须 --route")
        rows, meta = eia_p.series(
            args.route,
            facets=_parse_facets(args.facet),
            frequency=args.frequency,
            limit=args.limit,
            start=args.start,
            end=args.end,
        )
    elif sub == "steo":
        ids = [s.strip() for s in args.series.split(",")] if args.series else None
        rows, meta = eia_p.steo(ids, args.limit)
    elif sub == "weekly-supply":
        rows, meta = eia_p.weekly_supply(args.item, args.limit)
    elif sub == "refinery":
        rows, meta = eia_p.refinery_padd(args.padd, args.limit)
    else:
        raise SystemExit("[错误] eia 子命令: weekly-petroleum|weekly-gas|weekly-supply|refinery|series|steo")
    _finish(rows, meta, "eia", args.format, args.out)


def cmd_jodi(args):
    rows, meta = jodi_p.fetch(country=args.country, limit=args.limit)
    _finish(rows, meta, "jodi", args.format, args.out)


def cmd_usda(args):
    sub = args.usda_cmd
    if sub == "psd":
        if not args.commodity:
            raise SystemExit("[错误] usda psd 必须 --commodity")
        rows, meta = usda_p.psd(args.commodity, country=args.country, year=args.year, limit=args.limit)
    elif sub == "nass":
        if not args.commodity:
            raise SystemExit("[错误] usda nass 必须 --commodity")
        rows, meta = usda_p.nass(args.commodity, stat=args.stat, year=args.year, limit=args.limit)
    else:
        raise SystemExit("[错误] usda 子命令: psd|nass")
    _finish(rows, meta, f"usda-{sub}", args.format, args.out)


def cmd_faostat(args):
    if args.out:
        rows, meta = faostat_p.download(args.domain, args.out)
    else:
        rows, meta = faostat_p.catalog()
    _finish(rows, meta, "faostat", args.format, None if args.out else args.out)


def cmd_bgs(args):
    rows, meta = bgs_p.minerals(args.commodity, country=args.country, limit=args.limit)
    _finish(rows, meta, "bgs", args.format, args.out)


def cmd_gold(args):
    if args.gold_cmd == "reserves":
        rows, meta = gold_p.reserves(args.country, args.limit)
    elif args.gold_cmd == "purchases":
        rows, meta = gold_p.purchases(args.country, args.limit)
    elif args.gold_cmd == "production":
        rows, meta = gold_p.production(country=args.country, limit=args.limit)
    else:
        raise SystemExit("[错误] gold 子命令: reserves|purchases|production")
    _finish(rows, meta, "gold", args.format, args.out)


def cmd_lme(args):
    if args.lme_cmd != "stocks":
        raise SystemExit("[错误] lme 子命令只有 stocks")
    if args.file:
        rows, meta = lme_p.stocks(file_path=args.file)
        _finish(rows, meta, "lme", args.format, args.out)
        return
    if not args.out:
        raise SystemExit("[错误] lme stocks 必须 --out 或 --file")
    rows, meta = lme_p.stocks(out_dir=args.out)
    _finish(rows, meta, "lme", "json", None)


def cmd_gie(args):
    if args.gie_cmd == "storage":
        rows, meta = gie_p.storage(args.area, args.limit, start=args.start, end=args.end)
    elif args.gie_cmd == "lng":
        rows, meta = gie_p.lng(args.area, args.limit, start=args.start, end=args.end)
    else:
        raise SystemExit("[错误] gie 子命令: storage|lng")
    _finish(rows, meta, "gie", args.format, args.out)


def cmd_prices(args):
    src = args.source
    if src == "pinksheet":
        rows, meta = pink_p.prices(args.commodity, limit=args.limit)
        source = "pinksheet"
    elif src == "imf":
        if not args.commodity:
            raise SystemExit("[错误] prices --source imf 必须 --commodity")
        rows, meta = imf_p.prices(args.commodity, limit=args.limit)
        source = "imf"
    elif src == "eia":
        rows, meta = eia_p.prices(args.commodity or "wti", limit=args.limit)
        source = "eia"
    else:
        raise SystemExit("[错误] --source 为 pinksheet|imf|eia")
    _finish(rows, meta, source, args.format, args.out)


def cmd_cot(args):
    rows, meta = cftc_p.cot(
        args.market,
        limit=args.limit,
        report=args.report,
        combined=args.combined,
        year=args.year,
    )
    _finish(rows, meta, "cftc", args.format, args.out)


def cmd_opec(args):
    if args.opec_cmd == "news":
        rows, meta = opec_p.press(query=args.query, limit=args.limit, url=args.url)
        _finish(rows, meta, "opec", args.format, args.out)
        return
    if args.opec_cmd == "momr":
        if args.file:
            rows, meta = opec_p.momr(file_path=args.file)
            _finish(rows, meta, "opec-momr", args.format, args.out)
            return
        if not args.out:
            raise SystemExit("[错误] opec momr 必须 --out 或 --file")
        rows, meta = opec_p.momr(out_dir=args.out, month=args.month)
        _finish(rows, meta, "opec-momr", "json", None)
        return
    raise SystemExit("[错误] opec 子命令: news|momr")


def cmd_rigs(args):
    if args.list == "basins":
        rows, meta = bh_p.basins()
    else:
        rows, meta = bh_p.weekly(region=args.region, fuel=args.fuel, basin=args.basin, limit=args.limit)
    _finish(rows, meta, "bakerhughes", args.format, args.out)


def _add_io(p):
    p.add_argument("--format", default="json", choices=("json", "csv", "excel"))
    p.add_argument("--out", default=None)


def build_parser():
    p = argparse.ArgumentParser(prog="gcd.py", description="全球大宗商品基本面")
    sub = p.add_subparsers(dest="cmd", required=True)

    cat = sub.add_parser("catalog")
    cat.add_argument("--what", default="all")
    _add_io(cat)
    cat.set_defaults(func=cmd_catalog)

    src = sub.add_parser("sources")
    src.set_defaults(func=cmd_sources)

    cfg = sub.add_parser("config")
    cfg_sub = cfg.add_subparsers(dest="config_cmd")
    cfg_show = cfg_sub.add_parser("show")
    cfg_show.set_defaults(func=cmd_config)
    cfg_set = cfg_sub.add_parser("set")
    cfg_set.add_argument("name")
    cfg_set.add_argument("value")
    cfg_set.set_defaults(func=cmd_config)
    cfg.set_defaults(func=cmd_config)

    eia = sub.add_parser("eia")
    eia_sub = eia.add_subparsers(dest="eia_cmd", required=True)
    wp = eia_sub.add_parser("weekly-petroleum")
    wp.add_argument("--product", default="crude")
    wp.add_argument("--limit", type=int, default=12)
    _add_io(wp)
    wg = eia_sub.add_parser("weekly-gas")
    wg.add_argument("--limit", type=int, default=12)
    _add_io(wg)
    es = eia_sub.add_parser("series")
    es.add_argument("--route", required=True)
    es.add_argument("--facet", action="append", default=[])
    es.add_argument("--frequency", default="weekly")
    es.add_argument("--start", default=None)
    es.add_argument("--end", default=None)
    es.add_argument("--limit", type=int, default=12)
    _add_io(es)
    st = eia_sub.add_parser("steo")
    st.add_argument("--series", default=None)
    st.add_argument("--limit", type=int, default=18)
    _add_io(st)
    ws = eia_sub.add_parser("weekly-supply")
    ws.add_argument("--item", default="production")
    ws.add_argument("--limit", type=int, default=12)
    _add_io(ws)
    rf = eia_sub.add_parser("refinery")
    rf.add_argument("--padd", default="all")
    rf.add_argument("--limit", type=int, default=12)
    _add_io(rf)
    eia.set_defaults(func=cmd_eia)

    jodi = sub.add_parser("jodi")
    jodi.add_argument("--country", default=None)
    jodi.add_argument("--limit", type=int, default=24)
    _add_io(jodi)
    jodi.set_defaults(func=cmd_jodi)

    usda = sub.add_parser("usda")
    usda_sub = usda.add_subparsers(dest="usda_cmd", required=True)
    psd = usda_sub.add_parser("psd")
    psd.add_argument("--commodity", required=True)
    psd.add_argument("--country", default=None)
    psd.add_argument("--year", default=None)
    psd.add_argument("--limit", type=int, default=200)
    _add_io(psd)
    nass = usda_sub.add_parser("nass")
    nass.add_argument("--commodity", required=True)
    nass.add_argument("--stat", default="YIELD")
    nass.add_argument("--year", default=None)
    nass.add_argument("--limit", type=int, default=50)
    _add_io(nass)
    usda.set_defaults(func=cmd_usda)

    fao = sub.add_parser("faostat")
    fao.add_argument("--domain", default="QCL")
    fao.add_argument("--out", default=None)
    fao.add_argument("--format", default="json", choices=("json", "csv", "excel"))
    fao.set_defaults(func=cmd_faostat)

    bgs = sub.add_parser("bgs")
    bgs.add_argument("--commodity", default="copper")
    bgs.add_argument("--country", default=None)
    bgs.add_argument("--limit", type=int, default=20)
    _add_io(bgs)
    bgs.set_defaults(func=cmd_bgs)

    gold = sub.add_parser("gold")
    gold_sub = gold.add_subparsers(dest="gold_cmd", required=True)
    gr = gold_sub.add_parser("reserves")
    gr.add_argument("--country", required=True)
    gr.add_argument("--limit", type=int, default=24)
    _add_io(gr)
    gp = gold_sub.add_parser("purchases")
    gp.add_argument("--country", required=True)
    gp.add_argument("--limit", type=int, default=12)
    _add_io(gp)
    gpr = gold_sub.add_parser("production")
    gpr.add_argument("--country", default=None)
    gpr.add_argument("--limit", type=int, default=20)
    _add_io(gpr)
    gold.set_defaults(func=cmd_gold)

    lme = sub.add_parser("lme")
    lme_sub = lme.add_subparsers(dest="lme_cmd", required=True)
    stocks = lme_sub.add_parser("stocks")
    stocks.add_argument("--file", default=None)
    _add_io(stocks)
    lme.set_defaults(func=cmd_lme)

    gie = sub.add_parser("gie")
    gie_sub = gie.add_subparsers(dest="gie_cmd", required=True)
    gst = gie_sub.add_parser("storage")
    gst.add_argument("--area", default="eu")
    gst.add_argument("--from", dest="start", default=None)
    gst.add_argument("--to", dest="end", default=None)
    gst.add_argument("--limit", type=int, default=30)
    _add_io(gst)
    gln = gie_sub.add_parser("lng")
    gln.add_argument("--area", default="eu")
    gln.add_argument("--from", dest="start", default=None)
    gln.add_argument("--to", dest="end", default=None)
    gln.add_argument("--limit", type=int, default=30)
    _add_io(gln)
    gie.set_defaults(func=cmd_gie)

    prices = sub.add_parser("prices")
    prices.add_argument("--source", required=True, choices=("pinksheet", "imf", "eia"))
    prices.add_argument("--commodity", default=None)
    prices.add_argument("--limit", type=int, default=24)
    _add_io(prices)
    prices.set_defaults(func=cmd_prices)

    cot = sub.add_parser("cot")
    cot.add_argument("--market", default="crude")
    cot.add_argument("--report", default=None, choices=("legacy", "disagg", "tff", "cit"),
                     help="默认：黄金/白银 legacy（非商业），其余 disagg。四族不可混用")
    cot.add_argument("--combined", action="store_true")
    cot.add_argument("--year", default=None)
    cot.add_argument("--limit", type=int, default=8)
    _add_io(cot)
    cot.set_defaults(func=cmd_cot)

    opec = sub.add_parser("opec")
    opec_sub = opec.add_subparsers(dest="opec_cmd", required=True)
    onews = opec_sub.add_parser("news")
    onews.add_argument("--query", default=None)
    onews.add_argument("--url", default=None)
    onews.add_argument("--limit", type=int, default=15)
    _add_io(onews)
    omomr = opec_sub.add_parser("momr")
    omomr.add_argument("--month", default=None, help="YYYY-MM，默认当月")
    omomr.add_argument("--file", default=None)
    _add_io(omomr)
    opec.set_defaults(func=cmd_opec)

    rigs = sub.add_parser("rigs")
    rigs.add_argument("--region", default="na", choices=("us", "canada", "na"))
    rigs.add_argument("--fuel", default="total", choices=("oil", "gas", "misc", "total"))
    rigs.add_argument("--basin", default=None)
    rigs.add_argument("--list", default=None, choices=("basins",))
    rigs.add_argument("--limit", type=int, default=12)
    _add_io(rigs)
    rigs.set_defaults(func=cmd_rigs)

    return p


def main():
    os.chdir(common.SKILL_DIR)
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
    except SystemExit:
        raise
    except Exception as e:
        print(f"[错误] {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
