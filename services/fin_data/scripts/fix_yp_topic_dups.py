#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一次性迁移：清理 yp_topic_daily 重复行 + 补齐 UNIQUE 索引。

背景
- 老版本 MySQL 建 UNIQUE INDEX 时 "Specified key was too long" 失败，
  唯一约束从未生效 → 爬虫每次跑都在 yp_topic_daily 里插入重复行
  （同一个 source_id+date+plate_code 可能有几十份拷贝），导致
  总览"热门题材"卡显示重复内容。

做什么
1. 按 (source_id, date, plate_code) 分组，只保留 id 最大（= 最新写入）
   的一行，删掉其余的重复行
2. 对应地把 yp_topic_stocks 里悬空（topic_id 不在 daily 里的）stocks 清理
3. 如果 UNIQUE 索引不存在（或形式不对），(重建) CREATE UNIQUE INDEX
   带 (191) 前缀，保证后续 INSERT ... ON DUPLICATE KEY UPDATE 能真正去重

使用
    python3 scripts/fix_yp_topic_dups.py           # dry-run（默认）
    python3 scripts/fix_yp_topic_dups.py --apply   # 真正执行
"""

from __future__ import annotations

import argparse
import os
import sys

# 让脚本能直接 `python3 scripts/fix_yp_topic_dups.py` 运行
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _log(msg: str) -> None:
    print(msg, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="清理 yp_topic_daily 重复 + 重建 UNIQUE")
    ap.add_argument("--apply", action="store_true",
                    help="真正执行（默认 dry-run 只预览）")
    args = ap.parse_args()

    # 手动加载 .env（独立运行时 deploy.sh 的 env 不在）
    env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    if os.path.isfile(env_path):
        for line in open(env_path, encoding="utf-8"):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            os.environ.setdefault(k.strip(), v)

    from core.db_connection import get_connection, is_mysql

    if not is_mysql():
        _log("[info] 当前 DB_TYPE=sqlite，本脚本专治 MySQL 迁移遗留问题；SQLite 下 UNIQUE 约束一般已生效，无需处理。")
        return 0

    conn = get_connection()
    cur = conn.cursor()

    # 1) 统计重复
    cur.execute("""
        SELECT COUNT(*) AS total,
               COUNT(DISTINCT CONCAT(source_id,'|',`date`,'|',plate_code)) AS uniq
          FROM yp_topic_daily
    """)
    row = cur.fetchone()
    total, uniq = row["total"], row["uniq"]
    dups = total - uniq
    _log(f"yp_topic_daily: 总行数 {total}，去重后应有 {uniq}，多余的 {dups} 行")

    if dups > 0:
        _log(f"[{'apply' if args.apply else 'dry-run'}] 计划删除 {dups} 条重复行（保留每组 id 最大的）")
        if args.apply:
            # 先把保留的 id 落到临时表，方便后面两步删除都引用
            cur.execute("""
                CREATE TEMPORARY TABLE _keep_ids (id BIGINT PRIMARY KEY)
            """)
            cur.execute("""
                INSERT INTO _keep_ids (id)
                SELECT MAX(id)
                  FROM yp_topic_daily
                 GROUP BY source_id, `date`, plate_code
            """)
            # 外键约束要求 —— 先删 stocks 里引用了"将被删 topic"的行
            cur.execute("""
                DELETE s FROM yp_topic_stocks s
                 WHERE s.topic_id NOT IN (SELECT id FROM _keep_ids)
            """)
            deleted_stocks_fk = cur.rowcount
            _log(f"    先删 stocks（外键先行）: {deleted_stocks_fk} 行")

            cur.execute("""
                DELETE FROM yp_topic_daily
                 WHERE id NOT IN (SELECT id FROM _keep_ids)
            """)
            deleted_daily = cur.rowcount
            _log(f"    再删 daily: {deleted_daily} 行")

            cur.execute("DROP TEMPORARY TABLE _keep_ids")
            conn.commit()
    else:
        _log("    无重复，跳过")

    # 2) 再扫一遍 stocks 里可能的孤儿（理论上上一步已经清掉，但保险再做一次）
    cur.execute("""
        SELECT COUNT(*) AS n FROM yp_topic_stocks s
         WHERE NOT EXISTS (SELECT 1 FROM yp_topic_daily d WHERE d.id = s.topic_id)
    """)
    orphan = cur.fetchone()["n"]
    _log(f"yp_topic_stocks: 额外孤儿行数 {orphan}")
    if orphan > 0 and args.apply:
        cur.execute("""
            DELETE s FROM yp_topic_stocks s
             LEFT JOIN yp_topic_daily d ON d.id = s.topic_id
             WHERE d.id IS NULL
        """)
        conn.commit()
        _log(f"    实际删除 {cur.rowcount} 行孤儿 stocks")

    # 3) 检查 / 重建 UNIQUE 索引
    cur.execute("""
        SELECT INDEX_NAME, NON_UNIQUE
          FROM information_schema.STATISTICS
         WHERE TABLE_SCHEMA = DATABASE()
           AND TABLE_NAME = 'yp_topic_daily'
           AND INDEX_NAME = 'idx_yp_topic_daily_key'
         LIMIT 1
    """)
    existing = cur.fetchone()
    if existing and existing["NON_UNIQUE"] == 0:
        _log("UNIQUE 索引 idx_yp_topic_daily_key 已存在且唯一 ✓")
    else:
        if existing:
            _log(f"[{'apply' if args.apply else 'dry-run'}] 现有同名索引 NON_UNIQUE={existing['NON_UNIQUE']}，将 DROP 重建")
            if args.apply:
                cur.execute("DROP INDEX idx_yp_topic_daily_key ON yp_topic_daily")
                conn.commit()
        _log(f"[{'apply' if args.apply else 'dry-run'}] CREATE UNIQUE INDEX ... (source_id(191), `date`(191), plate_code(191))")
        if args.apply:
            try:
                cur.execute("""
                    CREATE UNIQUE INDEX idx_yp_topic_daily_key
                        ON yp_topic_daily(source_id(191), `date`(191), plate_code(191))
                """)
                conn.commit()
                _log("    索引重建成功 ✓")
            except Exception as e:
                _log(f"    索引重建失败：{e}")
                _log("    （若提示 'Duplicate entry'，说明去重没跑；先用 --apply 再跑一次）")

    conn.close()
    if not args.apply:
        _log("")
        _log("预览完毕。确认无误后重跑：python3 scripts/fix_yp_topic_dups.py --apply")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
