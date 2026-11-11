#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cleanup_tables.py — 按 retention 天数定期清理 fin-data MySQL 库的旧数据。

设计：
  - 配置在 config/cleanup_config.json，每张表显式声明 column/type/retention_days
  - 数据永久保留，默认配置的 tables 为空，脚本什么都不删；要设保留期须业务方明确要求
  - 默认 dry-run，日志前缀 [would-delete]；--apply 才真实 DELETE，前缀 [delete]
  - DELETE 按 LIMIT 分批提交，避免首跑积压时长时间锁表
  - 计数兼容 DictCursor（列名）和元组游标（row[0]）；不能对 dict 用下标 0
  - OPTIMIZE 默认不再每天跑：仅周日，且碎片率
    DATA_FREE / (DATA_LENGTH + INDEX_LENGTH) >= 阈值（默认 0.20）才执行。
    --optimize 忽略星期；--no-optimize 始终关闭，并优先于 --optimize
  - OPTIMIZE 走独立连接，read/write timeout 默认 600s。失败只记日志，
    不计入 failures，连接用完即关，不能把清理主连接拆掉
  - 每张表开始前 ping 主连接，失效就重建，避免一张表的断连拖垮后续表
  - 输出结构化日志（每张表一行 + 合计），方便注册成 cron_tasks 后查 cron_logs

用法：
  python3 cleanup_tables.py                # dry-run（默认）
  python3 cleanup_tables.py --apply        # 真实清理；OPTIMIZE 仍只在周日且碎片超阈值
  python3 cleanup_tables.py --apply --optimize
  python3 cleanup_tables.py --table cron_logs --apply --no-optimize

退出码：0=成功；1=配置错或连接错；2=部分表清理失败（其余仍会尝试）。
OPTIMIZE 失败不计入 failures。

大表首次 OPTIMIZE 不要靠周日 cron 撞上积压碎片，应另选低峰窗口手动执行（见部署说明）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

# 直接走 raw pymysql，不经 db_connection 的 _adapt_sql 包装层
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.db_config import DB_CHARSET, DB_HOST, DB_NAME, DB_PORT, DB_USER
from core.db_connection import get_connection

# 首跑可能删掉停更以来的积压。2000 行一批并在批间让出锁，避免一次大 DELETE。
DELETE_BATCH_SIZE = 2_000
BATCH_PAUSE_SECONDS = 0.05
# 生产 MYSQL_READ_TIMEOUT 默认 30s。emo_mover_interpret OPTIMIZE 会超过这个值并报 2013。
DEFAULT_OPTIMIZE_READ_TIMEOUT = 600
DEFAULT_OPTIMIZE_FRAGMENT_THRESHOLD = 0.20
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _now() -> datetime:
    return datetime.now()


def _count_cell(row) -> int:
    """DictCursor 的 COUNT 行没有下标 0；元组游标仍走 row[0]。"""
    if row is None:
        return 0
    if isinstance(row, dict):
        if "n" in row:
            value = row["n"]
        elif not row:
            value = 0
        else:
            value = next(iter(row.values()))
        return int(value or 0)
    return int(row[0] or 0)


def _row_value(row, name: str, index: int):
    if row is None:
        return None
    if isinstance(row, dict):
        lowered = {str(key).lower(): value for key, value in row.items()}
        return lowered.get(name.lower())
    return row[index]


def _ident(name: str) -> str:
    if not _IDENT.fullmatch(str(name or "")):
        raise ValueError(f"illegal identifier: {name!r}")
    return str(name)


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= 1 else default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


# ── 时间字段类型 → cutoff 字符串（datetime → SQL 可比较的字面量） ─────

def cutoff_value(col_type: str, days: int, *, now: datetime | None = None) -> str | int:
    """把 retention_days 折算成对应字段类型的 cutoff 值。

    所有 < cutoff 的行视为"过期"。语义上等价于"保留近 days 天"，
    边界处的行（exactly cutoff）保留。
    """
    now = now or _now()
    cutoff = now - timedelta(days=days)
    if col_type == "date_str":          # YYYY-MM-DD
        return cutoff.strftime("%Y-%m-%d")
    if col_type == "iso_str":           # YYYY-MM-DDTHH:MM:SS（cron_logs 用）
        return cutoff.strftime("%Y-%m-%dT%H:%M:%S")
    if col_type == "datetime":          # MySQL DATETIME 列
        return cutoff.strftime("%Y-%m-%d %H:%M:%S")
    if col_type == "unix_seconds":      # int 时间戳，秒
        return int(cutoff.timestamp())
    if col_type == "unix_ms":           # int 时间戳，毫秒
        return int(cutoff.timestamp() * 1000)
    if col_type == "date_int":          # 20260224 形式的 int
        return int(cutoff.strftime("%Y%m%d"))
    raise ValueError(f"unknown column type: {col_type}")


def fragment_ratio(data_free, data_length, index_length) -> float | None:
    """DATA_FREE / (DATA_LENGTH + INDEX_LENGTH)。分母为 0 时无法判断，返回 None。"""
    try:
        free = int(data_free or 0)
        size = int(data_length or 0) + int(index_length or 0)
    except (TypeError, ValueError):
        return None
    if size <= 0:
        return None
    return free / size


def optimize_window_open(*, disabled: bool, force: bool, now: datetime) -> bool:
    """--no-optimize 优先关闭；--optimize 强制打开；否则仅周日（本地时区）。"""
    if disabled:
        return False
    if force:
        return True
    return now.weekday() == 6


def open_cleanup_connection():
    return get_connection(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=db_password(),
        database=DB_NAME, charset=DB_CHARSET, autocommit=False,
    )


def open_optimize_connection(read_timeout: int):
    """OPTIMIZE 专用连接。超时放宽，且与清理主连接不是同一个 checkout。"""
    timeout = max(1, int(read_timeout))
    return get_connection(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=db_password(),
        database=DB_NAME, charset=DB_CHARSET, autocommit=False,
        read_timeout=timeout,
        write_timeout=timeout,
    )


def ensure_connection(conn, connect):
    """主循环每张表开始前确认连接还活着。ping 失败就关掉并重建。"""
    if conn is not None:
        try:
            conn.ping(reconnect=True)
            return conn
        except Exception as exc:
            print(
                f"  [reconnect] cleanup connection is dead "
                f"({type(exc).__name__}: {exc}); opening a new one"
            )
            try:
                conn.close()
            except Exception:
                pass
    return connect()


def read_fragment_ratio(conn, table_name: str) -> float | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT DATA_FREE AS data_free,
                   DATA_LENGTH AS data_length,
                   INDEX_LENGTH AS index_length
            FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s
            """,
            (DB_NAME, table_name),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return fragment_ratio(
        _row_value(row, "data_free", 0),
        _row_value(row, "data_length", 1),
        _row_value(row, "index_length", 2),
    )


def run_optimize_table(table_name: str, read_timeout: int) -> None:
    """在独立连接上 OPTIMIZE。调用方负责把异常记成非致命 optimize_error。"""
    opt_conn = open_optimize_connection(read_timeout)
    try:
        cur = opt_conn.cursor()
        try:
            cur.execute(f"OPTIMIZE TABLE `{table_name}`")
            cur.fetchall()
        finally:
            try:
                cur.close()
            except Exception:
                pass
    finally:
        try:
            opt_conn.close()
        except Exception:
            pass


def _optimize_after_delete(
    conn,
    out: dict,
    table_name: str,
    *,
    read_timeout: int,
    fragment_threshold: float | None,
) -> None:
    if fragment_threshold is not None and fragment_threshold > 0:
        try:
            ratio = read_fragment_ratio(conn, table_name)
        except Exception as exc:
            out["optimize_error"] = f"fragment lookup failed: {exc}"[:120]
            return
        out["fragment_ratio"] = None if ratio is None else round(ratio, 4)
        if ratio is None or ratio < fragment_threshold:
            shown = "unknown" if ratio is None else f"{ratio:.4f}"
            out["optimize_skipped"] = f"fragment {shown} < {fragment_threshold}"
            return
    try:
        run_optimize_table(table_name, read_timeout)
    except Exception as exc:
        # 2013 会让 pymysql 拆掉这条 OPTIMIZE 连接；上面的 finally 已关闭它。
        # 不要把异常抛回主连接，也不要因此把本表记成清理失败。
        out["optimize_error"] = str(exc)[:120]
        return
    out["optimized"] = True


# ── 单表清理 ─────────────────────────────────────────────

def cleanup_one_table(
    conn,
    table: str,
    cfg: dict,
    apply: bool,
    *,
    optimize: bool = True,
    batch_size: int = DELETE_BATCH_SIZE,
    optimize_read_timeout: int = DEFAULT_OPTIMIZE_READ_TIMEOUT,
    fragment_threshold: float | None = None,
) -> dict:
    """对一张表执行 dry-run 或 apply。返回结构化结果。

    dry-run 打印 [would-delete]；apply 打印 [delete]。真实删除按 batch_size
    分批提交。optimize=True 且删过行时，才可能在独立连接上 OPTIMIZE。

    Returns:
      {table, retention_days, cutoff, rows_total, rows_to_delete, deleted, error?}
    """
    out = {"table": table, "ok": False}
    try:
        table_name = _ident(table)
        col = _ident(cfg["column"])
        col_type = cfg["type"]
        days = int(cfg["retention_days"])
        if days < 1:
            raise ValueError(f"retention_days must be >= 1, got {days}")
        batch = int(batch_size)
        if batch < 1:
            raise ValueError("batch_size must be positive")
        cutoff = cutoff_value(col_type, days)

        out.update(retention_days=days, column=col, cutoff=cutoff)

        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) AS n FROM `{table_name}`")
            n_total = _count_cell(cur.fetchone())
            cur.execute(
                f"SELECT COUNT(*) AS n FROM `{table_name}` WHERE `{col}` < %s",
                (cutoff,),
            )
            n_old = _count_cell(cur.fetchone())
            out.update(rows_total=n_total, rows_to_delete=n_old, deleted=0)
            if apply:
                print(
                    f"  [delete] {table_name} retention={days}d "
                    f"cutoff={cutoff} rows={n_old}"
                )
            else:
                print(
                    f"  [would-delete] {table_name} retention={days}d "
                    f"cutoff={cutoff} rows={n_old}"
                )

            if not apply or n_old == 0:
                out["ok"] = True
                return out

            deleted_total = 0
            t0 = time.time()
            while True:
                cur.execute(
                    f"DELETE FROM `{table_name}` WHERE `{col}` < %s LIMIT {batch}",
                    (cutoff,),
                )
                conn.commit()
                rc = int(cur.rowcount or 0)
                deleted_total += rc
                if rc < batch:
                    break
                if BATCH_PAUSE_SECONDS:
                    time.sleep(BATCH_PAUSE_SECONDS)
                if time.time() - t0 > 600:
                    out["deleted"] = deleted_total
                    out["error"] = f"delete batched but timed out at {deleted_total}"
                    return out
            out["deleted"] = deleted_total

        # OPTIMIZE 在 with 之外，用另一条连接。碎片查询失败或 OPTIMIZE 失败都不致命。
        if optimize and deleted_total > 0:
            _optimize_after_delete(
                conn,
                out,
                table_name,
                read_timeout=optimize_read_timeout,
                fragment_threshold=fragment_threshold,
            )

        out["ok"] = True
        return out

    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
        return out


# ── 入口 ─────────────────────────────────────────────────

def load_config(path: Path) -> dict:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    tables = cfg.get("tables")
    if not isinstance(tables, dict):
        raise ValueError("config: 缺少 tables 节")
    return cfg


def db_password() -> str:
    """从 .env 或环境变量读 DB_PASSWORD。.env 优先级低于环境变量。"""
    pw = os.environ.get("DB_PASSWORD")
    if pw:
        return pw
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("DB_PASSWORD="):
                v = line.split("=", 1)[1].strip().strip('"').strip("'")
                if v:
                    return v
    raise RuntimeError("DB_PASSWORD not set (env or .env)")


def _optimize_banner(args, now: datetime) -> str:
    if args.no_optimize and args.optimize:
        return "off (--no-optimize overrides --optimize)"
    if args.no_optimize:
        return "off (--no-optimize)"
    threshold = args.optimize_min_fragment
    timeout = args.optimize_read_timeout
    detail = f"fragment>={threshold} timeout={timeout}s"
    if args.optimize:
        return f"on (--optimize, {detail})"
    if now.weekday() == 6:
        return f"on (Sunday, {detail})"
    return "off (not Sunday; pass --optimize to force)"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="fin-data 表清理")
    parser.add_argument("--config", default=str(Path(__file__).resolve().parent.parent / "config" / "cleanup_config.json"),
                        help="清理配置 JSON 路径")
    parser.add_argument("--apply", action="store_true",
                        help="真实清理（默认 dry-run 仅显示将删除的行数）")
    parser.add_argument("--table", help="仅清单表（不传则按 config 全跑）")
    parser.add_argument("--no-optimize", action="store_true",
                        help="本次不跑 OPTIMIZE TABLE（优先于 --optimize）")
    parser.add_argument("--optimize", action="store_true",
                        help="忽略星期限制，本次对碎片率达到阈值且删过行的表执行 OPTIMIZE")
    parser.add_argument(
        "--optimize-read-timeout",
        type=int,
        default=_env_int("CLEANUP_OPTIMIZE_READ_TIMEOUT", DEFAULT_OPTIMIZE_READ_TIMEOUT),
        help="OPTIMIZE 独立连接的 read/write timeout 秒数（默认 600，可用 CLEANUP_OPTIMIZE_READ_TIMEOUT）",
    )
    parser.add_argument(
        "--optimize-min-fragment",
        type=float,
        default=_env_float("CLEANUP_OPTIMIZE_MIN_FRAGMENT", DEFAULT_OPTIMIZE_FRAGMENT_THRESHOLD),
        help="碎片率阈值 DATA_FREE/(DATA_LENGTH+INDEX_LENGTH)；低于则跳过。0 表示不看碎片率（默认 0.20）",
    )
    args = parser.parse_args(argv)

    if args.optimize_read_timeout < 1:
        print("[FATAL] --optimize-read-timeout must be >= 1", file=sys.stderr)
        return 1
    if args.optimize_min_fragment < 0:
        print("[FATAL] --optimize-min-fragment must be >= 0", file=sys.stderr)
        return 1

    try:
        cfg = load_config(Path(args.config))
    except Exception as e:
        print(f"[FATAL] {e}", file=sys.stderr)
        return 1

    tables_cfg = cfg["tables"]
    if not tables_cfg:
        print("=== fin-data cleanup: 配置里没有要清理的表，数据全部保留 ===")
        return 0

    try:
        conn = open_cleanup_connection()
    except Exception as e:
        print(f"[FATAL] {e}", file=sys.stderr)
        return 1

    targets = [args.table] if args.table else list(tables_cfg.keys())
    now = _now()
    mode = "APPLY" if args.apply else "DRY-RUN"
    optimize = optimize_window_open(
        disabled=args.no_optimize, force=args.optimize, now=now,
    )
    print(f"=== fin-data cleanup [{mode}] start at {now:%Y-%m-%d %H:%M:%S} ===")
    print(f"  OPTIMIZE: {_optimize_banner(args, now)}")

    results = []
    failures = 0
    try:
        for t in targets:
            if t.startswith("_"):
                continue
            if t not in tables_cfg:
                print(f"  [SKIP] {t}: 不在配置里")
                continue
            try:
                conn = ensure_connection(conn, open_cleanup_connection)
            except Exception as e:
                print(f"[FATAL] reconnect failed: {e}", file=sys.stderr)
                return 1
            r = cleanup_one_table(
                conn,
                t,
                tables_cfg[t],
                args.apply,
                optimize=optimize,
                optimize_read_timeout=args.optimize_read_timeout,
                fragment_threshold=args.optimize_min_fragment if optimize else None,
            )
            results.append(r)
            if not r.get("ok"):
                failures += 1
            # 行内汇总
            if r.get("ok"):
                line = (f"  {r['table']:<28} keep={r.get('retention_days','?')}d "
                        f"cutoff={r.get('cutoff')!s:<22} "
                        f"total={r.get('rows_total',0):>9,} "
                        f"old={r.get('rows_to_delete',0):>9,} "
                        f"deleted={r.get('deleted',0):>9,}")
                if r.get("optimize_error"):
                    line += f"  ⚠ OPTIMIZE: {r['optimize_error'][:60]}"
                elif r.get("optimized"):
                    line += "  optimized"
                elif r.get("optimize_skipped"):
                    line += f"  optimize-skipped: {r['optimize_skipped'][:80]}"
                print(line)
            else:
                print(f"  {r['table']:<28} ❌ {r.get('error','?')}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

    total_old = sum(r.get("rows_to_delete", 0) for r in results)
    total_deleted = sum(r.get("deleted", 0) for r in results)
    old_label = "would-delete" if not args.apply else "to-delete"
    print(f"\n=== summary ===")
    print(f"  tables: {len(results)}    failures: {failures}")
    print(f"  rows_old ({old_label}): {total_old:,}")
    print(f"  rows_deleted_actual:     {total_deleted:,}")
    if not args.apply:
        print(f"  (dry-run — pass --apply to actually delete)")

    return 0 if failures == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
