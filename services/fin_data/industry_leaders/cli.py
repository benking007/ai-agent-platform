#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
industry_leaders CLI：手工维护龙头池子。

示例：
  python3 -m industry_leaders.cli init
  python3 -m industry_leaders.cli industry-add BK0475 半导体 --level 2 --parent BK04
  python3 -m industry_leaders.cli leader-add BK0475 002371 北方华创 --tier 1 --tag absolute --reason "设备龙头"
  python3 -m industry_leaders.cli leader-list --industry BK0475
  python3 -m industry_leaders.cli by-stock 002371
  python3 -m industry_leaders.cli export --fmt csv > leaders.csv
  python3 -m industry_leaders.cli seed   # 导入 data/seed.json 示例数据
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from . import schema, store, exporter, importer, seeds


def cmd_init(_args):
    schema.init_tables()
    print("[OK] industry_leaders 表已初始化")


def cmd_industry_add(args):
    item = store.add_industry(
        code=args.code, name=args.name,
        parent_code=args.parent, level=args.level,
        source=args.source, description=args.description,
    )
    print(json.dumps(item, ensure_ascii=False, indent=2))


def cmd_industry_list(args):
    items = store.list_industries(level=args.level, parent_code=args.parent)
    print(json.dumps({"count": len(items), "items": items}, ensure_ascii=False, indent=2))


def cmd_leader_add(args):
    item = store.add_leader(
        industry_code=args.industry, stock_code=args.code, stock_name=args.name,
        listing=args.listing,
        tier=args.tier, tag=args.tag, source=args.source,
        reason=args.reason, score=args.score, start_date=args.start,
    )
    print(json.dumps(item, ensure_ascii=False, indent=2))


def cmd_leader_list(args):
    items = store.list_leaders(
        industry_code=args.industry, tier=args.tier, tag=args.tag,
        listing=args.listing,
        active=None if args.all else True,
        limit=args.limit,
    )
    print(json.dumps({"count": len(items), "items": items}, ensure_ascii=False, indent=2))


def cmd_leader_remove(args):
    ok = store.remove_leader(args.id, end_date=args.end, note=args.note)
    print(json.dumps({"ok": ok, "id": args.id}, ensure_ascii=False))


def cmd_by_stock(args):
    items = store.list_industries_by_stock(
        args.code, active_only=not args.all, listing=args.listing,
    )
    print(json.dumps({"count": len(items), "items": items}, ensure_ascii=False, indent=2))


def cmd_import(args):
    print(json.dumps(
        importer.import_all(
            args.date,
            enable_decay=not args.no_decay,
            enable_demote=not args.no_demote,
            enable_st_check=not args.no_st,
        ),
        ensure_ascii=False, indent=2,
    ))


def cmd_decay(args):
    print(json.dumps(importer.daily_decay(args.date, decay=args.decay), ensure_ascii=False, indent=2))


def cmd_demote(args):
    print(json.dumps(importer.auto_demote_and_retire(args.date), ensure_ascii=False, indent=2))


def cmd_st_check(args):
    print(json.dumps(importer.check_st_delist(args.date), ensure_ascii=False, indent=2))


def cmd_auto_pool_review(args):
    """IND_EXT_AUTO 升格建议：列出累计共振多次的标的与可能的题材归类。"""
    out = importer.suggest_promote_auto_pool(
        min_score=args.min_score, min_history_events=args.min_events,
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_diff(args):
    out = store.diff_pool(
        from_date=args.from_date, to_date=args.to_date,
        industry_code=args.industry, listing=args.listing,
    )
    if args.summary:
        print(json.dumps({"from": out["from"], "to": out["to"], "summary": out["summary"]},
                         ensure_ascii=False, indent=2))
    else:
        print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_pool_review(args):
    """周维护建议：列出"建议升级 / 建议退池 / 沉默标的"三类清单。
    仅输出建议，不做修改；带 --apply 才执行 update/remove。"""
    leads = store.list_leaders(active=True, limit=10000)
    suggest_promote: list[dict] = []
    suggest_retire: list[dict] = []
    silent: list[dict] = []
    for r in leads:
        score = float(r.get("score") or 0)
        tier = int(r["tier"])
        # 低分候选（已经过 demote）：建议人工 review 是否退池
        if score < importer.RETIRE_SOFT_BELOW and tier == 3:
            suggest_retire.append({"id": r["id"], "stock_code": r["stock_code"],
                                    "stock_name": r["stock_name"], "tier": tier,
                                    "score": score, "industry_code": r["industry_code"]})
        # 高分候选未升 tier
        elif score >= importer.DEMOTE_TIER1_BELOW and tier > 1:
            suggest_promote.append({"id": r["id"], "stock_code": r["stock_code"],
                                    "stock_name": r["stock_name"],
                                    "current_tier": tier, "suggest_tier": 1,
                                    "score": score, "industry_code": r["industry_code"]})
        elif score >= importer.DEMOTE_TIER2_BELOW and tier > 2:
            suggest_promote.append({"id": r["id"], "stock_code": r["stock_code"],
                                    "stock_name": r["stock_name"],
                                    "current_tier": tier, "suggest_tier": 2,
                                    "score": score, "industry_code": r["industry_code"]})
    out = {
        "summary": {
            "promote": len(suggest_promote),
            "retire":  len(suggest_retire),
        },
        "suggest_promote": suggest_promote[:200],
        "suggest_retire":  suggest_retire[:200],
    }
    if args.apply:
        for it in suggest_promote:
            tag = "absolute" if it["suggest_tier"] == 1 else "sub"
            store.update_leader(it["id"], tier=it["suggest_tier"], tag=tag)
        for it in suggest_retire:
            store.remove_leader(it["id"], note="pool-review --apply")
        out["applied"] = True
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_export(args):
    if args.fmt == "csv":
        sys.stdout.write(exporter.export_csv(active_only=not args.all))
    else:
        print(json.dumps(exporter.export_json(active_only=not args.all), ensure_ascii=False, indent=2))


def cmd_seed(_args):
    seed_path = os.path.join(os.path.dirname(__file__), "data", "seed.json")
    if not os.path.isfile(seed_path):
        print(f"[ERROR] seed file not found: {seed_path}")
        sys.exit(1)
    with open(seed_path, "r", encoding="utf-8") as f:
        seed = json.load(f)
    schema.init_tables()
    n_ind = n_lead = 0
    for ind in seed.get("industries", []):
        store.add_industry(**ind)
        n_ind += 1
    for ld in seed.get("leaders", []):
        store.add_leader(**ld)
        n_lead += 1
    print(f"[OK] seed 完成: industries={n_ind}, leaders={n_lead}")


def cmd_seed_pack(args):
    """从 industry_leaders/seeds/<name>.py 加载主题种子写入。"""
    pack = seeds.load_pack(args.name)
    schema.init_tables()
    industries = getattr(pack, "INDUSTRIES", [])
    leaders = getattr(pack, "LEADERS", [])
    desc = getattr(pack, "DESCRIPTION", "")

    n_ind = n_lead = 0
    for ind in industries:
        store.add_industry(**ind)
        n_ind += 1
    for ld in leaders:
        store.add_leader(**ld)
        n_lead += 1
    print(f"[OK] seed-pack '{args.name}': {desc}")
    print(f"    industries={n_ind}, leaders={n_lead}")


def cmd_seed_list(_args):
    print(json.dumps({"available_packs": seeds.AVAILABLE_PACKS}, ensure_ascii=False, indent=2))


# 早期 data/seed.json 写入的样例行业（BK 系列），现已被 IND_* 体系替代
LEGACY_INDUSTRY_CODES = [
    "BK0438",  # 白酒
    "BK0471",  # 医疗器械
    "BK0475",  # 半导体
    "BK0493",  # 光伏设备
    "BK0735",  # 电池
    "BK1037",  # AI 算力
]


def cmd_prune_legacy(args):
    """
    清理早期 seed.json 留下的 BK 行业及其龙头。
    默认只是 dry-run，传 --apply 才真正执行；--hard 则物理删除（默认仅退池）。
    """
    from . import schema
    conn = schema.get_connection()
    try:
        # 默认只看仍在池或仍存活的；--hard 才看历史
        active_clause = "" if args.hard else " AND end_date IS NULL"
        rows = conn.execute(
            "SELECT id, industry_code, stock_code, stock_name, listing, end_date "
            "FROM industry_leaders WHERE industry_code IN (%s)%s" %
            (",".join("?" * len(LEGACY_INDUSTRY_CODES)), active_clause),
            LEGACY_INDUSTRY_CODES,
        ).fetchall()
        ind_rows = conn.execute(
            "SELECT code, name FROM industry_categories WHERE code IN (%s)" %
            ",".join("?" * len(LEGACY_INDUSTRY_CODES)),
            LEGACY_INDUSTRY_CODES,
        ).fetchall()

        report = {
            "legacy_industries": [dict(r) for r in ind_rows],
            "leaders": [dict(r) for r in rows],
            "leader_count": len(rows),
            "industry_count": len(ind_rows),
            "applied": False,
            "hard_delete": bool(args.hard),
        }
        if not args.apply:
            report["note"] = "dry-run；加 --apply 才真正修改；加 --hard 则物理删除而非退池"
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return

        if args.hard:
            for r in rows:
                store.remove_leader(r["id"], note="prune-legacy hard")
            conn.execute(
                "DELETE FROM industry_leaders WHERE industry_code IN (%s)" %
                ",".join("?" * len(LEGACY_INDUSTRY_CODES)),
                LEGACY_INDUSTRY_CODES,
            )
        else:
            for r in rows:
                if r["end_date"] is None:
                    store.remove_leader(r["id"], note="prune-legacy: 早期 BK 行业，统一迁移至 IND_*")
        conn.execute(
            "DELETE FROM industry_categories WHERE code IN (%s)" %
            ",".join("?" * len(LEGACY_INDUSTRY_CODES)),
            LEGACY_INDUSTRY_CODES,
        )
        conn.commit()
        report["applied"] = True
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        conn.close()


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="行业龙头池 CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="初始化表").set_defaults(fn=cmd_init)

    p = sub.add_parser("industry-add", help="新增行业")
    p.add_argument("code")
    p.add_argument("name")
    p.add_argument("--parent", default=None)
    p.add_argument("--level", type=int, default=1)
    p.add_argument("--source", default="manual")
    p.add_argument("--description", default=None)
    p.set_defaults(fn=cmd_industry_add)

    p = sub.add_parser("industry-list", help="行业列表")
    p.add_argument("--level", type=int, default=None)
    p.add_argument("--parent", default=None)
    p.set_defaults(fn=cmd_industry_list)

    p = sub.add_parser("leader-add", help="新增龙头")
    p.add_argument("industry", help="行业 code")
    p.add_argument("code", help="股票代码：A 股 6 位；港股 5 位或 00700.HK")
    p.add_argument("name", help="股票名称")
    p.add_argument("--listing", choices=["CN", "HK"], default="CN", help="上市地，默认 CN")
    p.add_argument("--tier", type=int, default=3)
    p.add_argument("--tag", default="candidate")
    p.add_argument("--source", default="manual")
    p.add_argument("--reason", default=None)
    p.add_argument("--score", type=float, default=0.0)
    p.add_argument("--start", default=None)
    p.set_defaults(fn=cmd_leader_add)

    p = sub.add_parser("leader-list", help="龙头池列表")
    p.add_argument("--industry", default=None)
    p.add_argument("--tier", type=int, default=None)
    p.add_argument("--tag", default=None)
    p.add_argument("--all", action="store_true", help="含已退池")
    p.add_argument("--limit", type=int, default=200)
    p.add_argument("--listing", choices=["CN", "HK"], default=None, help="仅 CN 或 HK；不传则全部")
    p.set_defaults(fn=cmd_leader_list)

    p = sub.add_parser("leader-remove", help="退池")
    p.add_argument("id", type=int)
    p.add_argument("--end", default=None)
    p.add_argument("--note", default=None)
    p.set_defaults(fn=cmd_leader_remove)

    p = sub.add_parser("by-stock", help="按股票反查行业龙头身份")
    p.add_argument("code")
    p.add_argument("--all", action="store_true")
    p.add_argument("--listing", choices=["CN", "HK"], default=None, help="指定上市地；不传则 A/H 各匹配一次")
    p.set_defaults(fn=cmd_by_stock)

    p = sub.add_parser("import", help="一键自动归集（含 decay/加分/ST检测/降级退池）")
    p.add_argument("date", help="YYYY-MM-DD")
    p.add_argument("--no-decay", action="store_true", help="跳过 score 衰减")
    p.add_argument("--no-demote", action="store_true", help="跳过自动降级/软退池")
    p.add_argument("--no-st", action="store_true", help="跳过 ST/退市检测")
    p.set_defaults(fn=cmd_import)

    p = sub.add_parser("decay", help="单独执行每日 score 衰减")
    p.add_argument("date", help="YYYY-MM-DD")
    p.add_argument("--decay", type=float, default=importer.DECAY_PER_DAY, help="衰减分（默认 2.0）")
    p.set_defaults(fn=cmd_decay)

    p = sub.add_parser("demote", help="单独执行自动降级 + 软退池")
    p.add_argument("date", help="YYYY-MM-DD")
    p.set_defaults(fn=cmd_demote)

    p = sub.add_parser("st-check", help="扫描在池标的 ST/退市倾向并强制退池")
    p.add_argument("date", help="YYYY-MM-DD")
    p.set_defaults(fn=cmd_st_check)

    p = sub.add_parser("diff", help="对比两个日期之间池子变化")
    p.add_argument("from_date", help="起始日期（不含）")
    p.add_argument("to_date", help="结束日期（含）")
    p.add_argument("--industry", default=None)
    p.add_argument("--listing", choices=["CN", "HK"], default=None)
    p.add_argument("--summary", action="store_true", help="仅打印聚合统计")
    p.set_defaults(fn=cmd_diff)

    p = sub.add_parser("pool-review", help="周维护：输出升降级/退池建议（默认 dry-run）")
    p.add_argument("--apply", action="store_true", help="实际执行 update/remove")
    p.set_defaults(fn=cmd_pool_review)

    p = sub.add_parser("auto-pool-review",
                       help="IND_EXT_AUTO 自动池升格建议：列出可手工归类的高分共振标的")
    p.add_argument("--min-score", type=float, default=60.0)
    p.add_argument("--min-events", type=int, default=3)
    p.set_defaults(fn=cmd_auto_pool_review)

    p = sub.add_parser("export", help="导出 JSON/CSV")
    p.add_argument("--fmt", choices=["json", "csv"], default="json")
    p.add_argument("--all", action="store_true", help="含已退池")
    p.set_defaults(fn=cmd_export)

    sub.add_parser("seed", help="导入示例 data/seed.json").set_defaults(fn=cmd_seed)

    p = sub.add_parser("seed-pack", help="导入主题种子（industry_leaders/seeds/<name>.py）")
    p.add_argument("name", help="种子模块名，如 chip_semiconductor")
    p.set_defaults(fn=cmd_seed_pack)

    sub.add_parser("seed-list", help="列出可用主题种子").set_defaults(fn=cmd_seed_list)

    p = sub.add_parser(
        "prune-legacy",
        help="清理早期 BK 行业 (BK0438/0471/0475/0493/0735/1037) 及其龙头",
    )
    p.add_argument("--apply", action="store_true", help="真正执行清理；不加则 dry-run")
    p.add_argument("--hard", action="store_true", help="物理删除（默认仅退池）")
    p.set_defaults(fn=cmd_prune_legacy)

    return ap


def main() -> int:
    args = build_parser().parse_args()
    args.fn(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
