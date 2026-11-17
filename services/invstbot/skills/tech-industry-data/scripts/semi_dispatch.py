#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""半导体数据命令分发器，由 tech.py 的 `semi` 命令调用：python scripts/tech.py semi <子命令> [参数]
命令清单、层级与口径标签统一在 tech.py 的 CATALOG（`tech.py catalog --what semi`）。
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from providers import common
from providers import eto as eto_p
from providers import fred as fred_p
from providers import korea as korea_p
from providers import macro as macro_p
from providers import seaj as seaj_p
from providers import semi_org as semi_p
from providers import sia as sia_p
from providers import siliconanalysts as sa_p
from providers import taiwan as taiwan_p
from providers import trade as trade_p
from providers import trendforce as tf_p
from providers import tsmc as tsmc_p
from providers import gartner as gartner_p
from providers import wsts as wsts_p


def _finish(rows, meta, source, fmt, out):
    print(f"本次数据来源: {source}", file=sys.stderr)
    common.write_records(rows, fmt=fmt, output=out, source=source, meta=meta)


def _cmd_wsts(args):
    if args.wsts_cmd == "billings":
        rows, meta = wsts_p.billings(series=args.series, limit=args.limit, region=args.region)
        _finish(rows, meta, "wsts", args.format, args.out)
    else:
        rows, meta = wsts_p.forecast()
        _finish(rows, meta, "wsts-forecast", args.format, args.out)


def _cmd_sia(args):
    if args.sia_cmd == "monthly":
        rows, meta = sia_p.monthly(args.period)
    else:
        rows, meta = sia_p.listing(args.limit)
    _finish(rows, meta, "sia", args.format, args.out)


def _cmd_semi_org(args):
    if args.semi_cmd == "wafer":
        rows, meta = semi_p.wafer()
    elif args.semi_cmd == "billings":
        rows, meta = semi_p.billings(args.limit)
    else:
        rows, meta = semi_p.forecast(args.limit)
    _finish(rows, meta, f"semi-{args.semi_cmd}", args.format, args.out)


def _cmd_seaj(args):
    if args.seaj_cmd == "billings":
        rows, meta = seaj_p.billings(args.limit)
        _finish(rows, meta, "seaj", args.format, args.out)
    else:
        rows, meta = seaj_p.wwsems()
        _finish(rows, meta, "seaj-wwsems", args.format, args.out)


def _cmd_trade(args):
    rows, meta = trade_p.eurostat(cn=args.cn or args.hs, period=args.period, reporter=args.reporter, partner=args.partner, flow=args.flow, limit=args.limit)
    _finish(rows, meta, "eurostat-comext", args.format, args.out)


def _cmd_korea(args):
    if args.korea_cmd == "motie":
        rows, meta = korea_p.motie(args.limit)
        _finish(rows, meta, "korea-motie", args.format, args.out)
    else:
        rows, meta = korea_p.monthly(hs=args.hs, limit=args.limit)
        _finish(rows, meta, "korea-customs", args.format, args.out)


def _cmd_taiwan(args):
    if args.taiwan_cmd == "value":
        rows, meta = taiwan_p.value(args.limit)
        _finish(rows, meta, "tsia", args.format, args.out)
    else:
        rows, meta = taiwan_p.orders(item=args.item, limit=args.limit, file_path=args.file)
        _finish(rows, meta, "taiwan-orders", args.format, args.out)


def _cmd_tsmc(args):
    rows, meta = tsmc_p.monthly(args.limit)
    _finish(rows, meta, "tsmc-monthly-revenue", args.format, args.out)


def _cmd_gartner(args):
    if args.gartner_cmd == "save":
        rows, meta = gartner_p.save(url=args.url, out_path=args.out)
        _finish(rows, meta, "gartner-save", args.format, None)
    elif args.gartner_cmd == "ranking":
        rows, meta = gartner_p.ranking(url=args.url, file_path=args.file)
        _finish(rows, meta, "gartner-ranking", args.format, args.out)
    else:
        rows, meta = gartner_p.forecast(url=args.url, file_path=args.file)
        _finish(rows, meta, "gartner-forecast", args.format, args.out)


def _cmd_fred(args):
    rows, meta = fred_p.observations(args.series, args.limit)
    _finish(rows, meta, "fred", args.format, args.out)


def _cmd_eurostat(args):
    rows, meta = macro_p.eurostat_ip(args.nace, args.limit)
    _finish(rows, meta, "eurostat-ip", args.format, args.out)


def _cmd_share(args):
    rows, meta = tf_p.share(args.segment, args.limit)
    _finish(rows, meta, "trendforce", args.format, args.out)


def _cmd_chain(args):
    rows, meta = eto_p.chain(input_name=args.input, country=args.country, top=args.top)
    _finish(rows, meta, "eto", args.format, args.out)


def _cmd_sa(args):
    rows, meta = sa_p.fetch(args.sa_cmd, args.limit)
    _finish(rows, meta, "silicon-analysts", args.format, args.out)


# ============================================================
# Parser
# ============================================================

def _add_io(p):
    p.add_argument("--format", default="json", choices=("json", "csv", "excel"))
    p.add_argument("--out", default=None)


def build_parser():
    p = argparse.ArgumentParser(prog="tech semi", description="内置半导体数据")
    sub = p.add_subparsers(dest="cmd", required=True)

    wsts = sub.add_parser("wsts")
    wsts_sub = wsts.add_subparsers(dest="wsts_cmd", required=True)
    wb = wsts_sub.add_parser("billings")
    wb.add_argument("--series", default="monthly", choices=("monthly", "3mma"))
    wb.add_argument("--region", default=None)
    wb.add_argument("--limit", type=int, default=24)
    _add_io(wb)
    wf = wsts_sub.add_parser("forecast"); _add_io(wf)
    wsts.set_defaults(func=_cmd_wsts)

    sia = sub.add_parser("sia")
    sia_sub = sia.add_subparsers(dest="sia_cmd", required=True)
    sm = sia_sub.add_parser("monthly"); sm.add_argument("--period", default=None); _add_io(sm)
    sl = sia_sub.add_parser("list"); sl.add_argument("--limit", type=int, default=12); _add_io(sl)
    sia.set_defaults(func=_cmd_sia)

    semi_p_cmd = sub.add_parser("semi")
    semi_sub = semi_p_cmd.add_subparsers(dest="semi_cmd", required=True)
    sw = semi_sub.add_parser("wafer"); _add_io(sw)
    sb = semi_sub.add_parser("billings"); sb.add_argument("--limit", type=int, default=6); _add_io(sb)
    sf = semi_sub.add_parser("forecast"); sf.add_argument("--limit", type=int, default=4); _add_io(sf)
    semi_p_cmd.set_defaults(func=_cmd_semi_org)

    seaj = sub.add_parser("seaj")
    seaj_sub = seaj.add_subparsers(dest="seaj_cmd", required=True)
    sj = seaj_sub.add_parser("billings"); sj.add_argument("--limit", type=int, default=24); _add_io(sj)
    sws = seaj_sub.add_parser("wwsems"); _add_io(sws)
    seaj.set_defaults(func=_cmd_seaj)

    trade = sub.add_parser("trade")
    trade_sub = trade.add_subparsers(dest="trade_cmd", required=True)
    te = trade_sub.add_parser("eurostat")
    te.add_argument("--cn", default=None); te.add_argument("--hs", default="8542")
    te.add_argument("--reporter", default="EU27_2020"); te.add_argument("--partner", default="CN")
    te.add_argument("--flow", default="2"); te.add_argument("--period", default=None)
    te.add_argument("--limit", type=int, default=24)
    _add_io(te)
    trade.set_defaults(func=_cmd_trade)

    kr = sub.add_parser("korea")
    kr.add_argument("korea_cmd", nargs="?", default="exports", choices=("exports", "motie"))
    kr.add_argument("--kind", default="monthly", choices=("monthly",))
    kr.add_argument("--hs", default="8542")
    kr.add_argument("--limit", type=int, default=12)
    _add_io(kr)
    kr.set_defaults(func=_cmd_korea)

    tw = sub.add_parser("taiwan")
    tw_sub = tw.add_subparsers(dest="taiwan_cmd", required=True)
    to_ = tw_sub.add_parser("orders")
    to_.add_argument("--item", default="electronics"); to_.add_argument("--limit", type=int, default=24)
    to_.add_argument("--file", default=None); _add_io(to_)
    tv = tw_sub.add_parser("value"); tv.add_argument("--limit", type=int, default=4); _add_io(tv)
    tw.set_defaults(func=_cmd_taiwan)

    ts = sub.add_parser("tsmc")
    ts.add_argument("--limit", type=int, default=12); _add_io(ts)
    ts.set_defaults(func=_cmd_tsmc)

    fr = sub.add_parser("fred")
    fr.add_argument("--series", default="ipg3344s"); fr.add_argument("--limit", type=int, default=24); _add_io(fr)
    fr.set_defaults(func=_cmd_fred)

    eu = sub.add_parser("eurostat")
    eu_sub = eu.add_subparsers(dest="eurostat_cmd", required=True)
    eip = eu_sub.add_parser("ip"); eip.add_argument("--nace", default="C26"); eip.add_argument("--limit", type=int, default=24); _add_io(eip)
    eu.set_defaults(func=_cmd_eurostat)

    sh = sub.add_parser("share")
    sh.add_argument("--segment", default="foundry", choices=("foundry", "dram", "nand", "hbm"))
    sh.add_argument("--limit", type=int, default=4)
    _add_io(sh)
    sh.set_defaults(func=_cmd_share)

    ga = sub.add_parser("gartner")
    ga.add_argument("gartner_cmd", choices=("save", "ranking", "forecast"))
    ga.add_argument("--url", default=None); ga.add_argument("--file", default=None)
    _add_io(ga)
    ga.set_defaults(func=_cmd_gartner)

    ch = sub.add_parser("chain")
    ch.add_argument("--input", default=None); ch.add_argument("--country", default=None)
    ch.add_argument("--top", type=int, default=20)
    _add_io(ch)
    ch.set_defaults(func=_cmd_chain)

    sa = sub.add_parser("sa")
    sa_sub = sa.add_subparsers(dest="sa_cmd", required=True)
    for name in ("fabs", "allocation", "wfe", "fab-events", "policy", "hbm-pricing", "wafer-pricing"):
        sp = sa_sub.add_parser(name); sp.add_argument("--limit", type=int, default=50); _add_io(sp)
    sa.set_defaults(func=_cmd_sa)

    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except SystemExit:
        raise
    except Exception as e:
        print(f"[错误] {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
