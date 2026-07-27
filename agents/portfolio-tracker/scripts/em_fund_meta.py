"""em_fund_meta — 东财全量基金代码 + 基金公司目录

数据源：
  - http://fund.eastmoney.com/js/fundcode_search.js (~3MB, ~27k 只基金)
      格式：var r = [[code, pinyin_short, name, type, pinyin_full], ...];
  - http://fund.eastmoney.com/js/jjjz_gs.js?dt=<ts> (~6KB, ~200 家基金公司)
      格式：var gs = {op: [[id, name], ...]};

落 SQLite（data/em_fund_meta.db）。每周全量替换。

查询 API：
  - lookup_fund(code) → {name, fund_type, short_pinyin, full_pinyin}
  - search_fund_by_name(keyword, limit=20) → list of matches
  - list_funds_by_type(fund_type, limit=50) → list
  - lookup_company(company_id) → {name}
  - search_company_by_name(keyword) → list

每周日 22:00 cron 跑 refresh()。
"""
from __future__ import annotations
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path
from typing import Optional

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "em_fund_meta.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

FUNDCODE_URL = "http://fund.eastmoney.com/js/fundcode_search.js"
COMPANY_URL = "http://fund.eastmoney.com/js/jjjz_gs.js?dt={ts}"

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
REFRESH_TTL_SEC = 7 * 86400  # 7 天默认有效期


# ───────────────────── DB Init ─────────────────────

def _init_db() -> None:
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS fund_meta (
                code TEXT PRIMARY KEY,
                short_pinyin TEXT,
                name TEXT NOT NULL,
                fund_type TEXT,
                full_pinyin TEXT,
                updated_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_fund_name ON fund_meta(name);
            CREATE INDEX IF NOT EXISTS idx_fund_type ON fund_meta(fund_type);

            CREATE TABLE IF NOT EXISTS fund_company (
                company_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_company_name ON fund_company(name);

            CREATE TABLE IF NOT EXISTS meta_sync_log (
                source TEXT PRIMARY KEY,
                last_sync_at INTEGER NOT NULL,
                row_count INTEGER,
                bytes_downloaded INTEGER,
                etag TEXT
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


_init_db()


# ───────────────────── Fetch + Parse ─────────────────────

def _fetch_url(url: str, timeout: float = 30.0) -> tuple[str, int, str | None]:
    """返回 (text, bytes_downloaded, etag)。"""
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Referer": "http://fund.eastmoney.com/"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        etag = resp.headers.get("ETag")
    text = raw.decode("utf-8-sig", errors="replace")
    return text, len(raw), etag


def _parse_fundcode_js(js_text: str) -> list[tuple[str, str, str, str, str]]:
    """解析 var r = [[code, pinyin_short, name, type, pinyin_full], ...];"""
    m = re.search(r'var\s+r\s*=\s*(\[.+?\])\s*;?\s*$', js_text, re.DOTALL)
    if not m:
        # alternative: at end of file no semicolon
        m = re.search(r'var\s+r\s*=\s*(\[.+\])', js_text, re.DOTALL)
    if not m:
        raise ValueError("fundcode_search: cannot locate var r assignment")
    arr = json.loads(m.group(1))
    out: list[tuple[str, str, str, str, str]] = []
    for row in arr:
        if not isinstance(row, list) or len(row) < 3:
            continue
        code = (row[0] or "").strip()
        if not code:
            continue
        short = (row[1] or "").strip()
        name = (row[2] or "").strip()
        ftype = (row[3] or "").strip() if len(row) > 3 else ""
        full = (row[4] or "").strip() if len(row) > 4 else ""
        out.append((code, short, name, ftype, full))
    return out


def _parse_company_js(js_text: str) -> list[tuple[str, str]]:
    """解析 var gs={op:[[id,name], ...]};

    op 是嵌套 [...]，简单 .+? 非贪婪匹配会被里层的 ] 截断。
    用另一思路：定位 op:[ 开始，到 末尾 ]};/ 之前。
    """
    start = js_text.find("op:[")
    if start < 0:
        raise ValueError("jjjz_gs: 'op:[' not found")
    # 跳过 'op:'
    bracket_start = js_text.find("[", start)
    # 用括号配平
    depth = 0
    i = bracket_start
    while i < len(js_text):
        c = js_text[i]
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                break
        i += 1
    if depth != 0:
        raise ValueError("jjjz_gs: unbalanced brackets in op array")
    raw = js_text[bracket_start : i + 1]
    arr = json.loads(raw)
    out: list[tuple[str, str]] = []
    for row in arr:
        if not isinstance(row, list) or len(row) < 2:
            continue
        cid = (row[0] or "").strip()
        cname = (row[1] or "").strip()
        if cid and cname:
            out.append((cid, cname))
    return out


# ───────────────────── Refresh (incremental + full) ─────────────────────

def _get_last_sync(source: str) -> Optional[dict]:
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute(
            "SELECT last_sync_at, row_count, bytes_downloaded, etag FROM meta_sync_log WHERE source=?",
            (source,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return {
            "last_sync_at": row[0], "row_count": row[1],
            "bytes_downloaded": row[2], "etag": row[3],
        }
    finally:
        conn.close()


def _log_sync(source: str, row_count: int, bytes_dl: int, etag: str | None) -> None:
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute(
            """INSERT OR REPLACE INTO meta_sync_log
               (source, last_sync_at, row_count, bytes_downloaded, etag)
               VALUES (?, ?, ?, ?, ?)""",
            (source, int(time.time()), row_count, bytes_dl, etag),
        )
        conn.commit()
    finally:
        conn.close()


def refresh_funds(force: bool = False) -> dict:
    """全量替换 fund_meta 表。"""
    last = _get_last_sync("fundcode_search")
    if not force and last and int(time.time()) - last["last_sync_at"] < REFRESH_TTL_SEC:
        return {
            "ok": True, "skipped": True,
            "reason": "TTL not expired",
            "last_sync_at": last["last_sync_at"],
            "row_count": last["row_count"],
        }

    try:
        text, bytes_dl, etag = _fetch_url(FUNDCODE_URL)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"fetch failed: {exc}"}

    try:
        rows = _parse_fundcode_js(text)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"parse failed: {exc}"}

    now = int(time.time())
    conn = sqlite3.connect(DB_PATH)
    try:
        # 增量 upsert + 标记当前 sync 的 updated_at
        conn.executemany(
            """INSERT OR REPLACE INTO fund_meta
               (code, short_pinyin, name, fund_type, full_pinyin, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            [(c, sp, n, ft, fp, now) for (c, sp, n, ft, fp) in rows],
        )
        # 清理本次未出现的旧记录（基金清盘退场）
        delete_cur = conn.execute(
            "DELETE FROM fund_meta WHERE updated_at < ?",
            (now,),
        )
        deleted = delete_cur.rowcount
        conn.commit()
    finally:
        conn.close()

    _log_sync("fundcode_search", len(rows), bytes_dl, etag)
    return {
        "ok": True, "skipped": False,
        "row_count": len(rows),
        "bytes_downloaded": bytes_dl,
        "deleted_stale": deleted,
        "etag": etag,
    }


def refresh_companies(force: bool = False) -> dict:
    """全量替换 fund_company 表。"""
    last = _get_last_sync("jjjz_gs")
    if not force and last and int(time.time()) - last["last_sync_at"] < REFRESH_TTL_SEC:
        return {
            "ok": True, "skipped": True, "reason": "TTL not expired",
            "row_count": last["row_count"],
        }
    ts = str(int(time.time() * 1000))
    try:
        text, bytes_dl, etag = _fetch_url(COMPANY_URL.format(ts=ts))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"fetch failed: {exc}"}

    try:
        rows = _parse_company_js(text)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"parse failed: {exc}"}

    now = int(time.time())
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.executemany(
            """INSERT OR REPLACE INTO fund_company (company_id, name, updated_at)
               VALUES (?, ?, ?)""",
            [(cid, name, now) for (cid, name) in rows],
        )
        delete_cur = conn.execute(
            "DELETE FROM fund_company WHERE updated_at < ?",
            (now,),
        )
        deleted = delete_cur.rowcount
        conn.commit()
    finally:
        conn.close()

    _log_sync("jjjz_gs", len(rows), bytes_dl, etag)
    return {
        "ok": True, "skipped": False,
        "row_count": len(rows),
        "bytes_downloaded": bytes_dl,
        "deleted_stale": deleted,
        "etag": etag,
    }


def refresh_all(force: bool = False) -> dict:
    """两表都跑一次。"""
    return {
        "funds": refresh_funds(force=force),
        "companies": refresh_companies(force=force),
    }


# ───────────────────── Query API ─────────────────────

def _ensure_data_present() -> bool:
    """若本地表空，自动触发一次 refresh。"""
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute("SELECT COUNT(*) FROM fund_meta")
        n = cur.fetchone()[0]
    finally:
        conn.close()
    if n == 0:
        refresh_funds()
    return True


def lookup_fund(code: str) -> Optional[dict]:
    """按代码查基金。返回 None 表示不存在。"""
    code = (code or "").strip().split(".")[0].zfill(6)
    if not code.isdigit() or len(code) != 6:
        return None
    _ensure_data_present()
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute(
            "SELECT code, short_pinyin, name, fund_type, full_pinyin "
            "FROM fund_meta WHERE code=?",
            (code,),
        )
        row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return {
        "code": row[0], "short_pinyin": row[1],
        "name": row[2], "fund_type": row[3], "full_pinyin": row[4],
    }


def search_fund_by_name(keyword: str, limit: int = 20) -> list[dict]:
    """按名称模糊匹配。"""
    kw = (keyword or "").strip()
    if not kw:
        return []
    _ensure_data_present()
    pat = f"%{kw}%"
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute(
            "SELECT code, name, fund_type FROM fund_meta "
            "WHERE name LIKE ? OR full_pinyin LIKE ? OR short_pinyin LIKE ? "
            "LIMIT ?",
            (pat, pat.upper(), pat.upper(), limit),
        )
        return [
            {"code": r[0], "name": r[1], "fund_type": r[2]}
            for r in cur.fetchall()
        ]
    finally:
        conn.close()


def list_funds_by_type(fund_type: str, limit: int = 50) -> list[dict]:
    _ensure_data_present()
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute(
            "SELECT code, name FROM fund_meta WHERE fund_type=? LIMIT ?",
            (fund_type, limit),
        )
        return [{"code": r[0], "name": r[1]} for r in cur.fetchall()]
    finally:
        conn.close()


def list_fund_types() -> list[dict]:
    _ensure_data_present()
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute(
            "SELECT fund_type, COUNT(*) FROM fund_meta GROUP BY fund_type ORDER BY 2 DESC"
        )
        return [{"type": r[0], "count": r[1]} for r in cur.fetchall()]
    finally:
        conn.close()


def lookup_company(company_id: str) -> Optional[dict]:
    cid = (company_id or "").strip()
    if not cid:
        return None
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute(
            "SELECT company_id, name FROM fund_company WHERE company_id=?",
            (cid,),
        )
        row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return {"company_id": row[0], "name": row[1]}


def search_company_by_name(keyword: str, limit: int = 20) -> list[dict]:
    kw = (keyword or "").strip()
    if not kw:
        return []
    pat = f"%{kw}%"
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute(
            "SELECT company_id, name FROM fund_company WHERE name LIKE ? LIMIT ?",
            (pat, limit),
        )
        return [{"company_id": r[0], "name": r[1]} for r in cur.fetchall()]
    finally:
        conn.close()


def stats() -> dict:
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute("SELECT COUNT(*) FROM fund_meta")
        n_funds = cur.fetchone()[0]
        cur = conn.execute("SELECT COUNT(*) FROM fund_company")
        n_companies = cur.fetchone()[0]
        cur = conn.execute("SELECT source, last_sync_at, row_count FROM meta_sync_log")
        sync = {r[0]: {"last_sync_at": r[1], "row_count": r[2]} for r in cur.fetchall()}
    finally:
        conn.close()
    return {
        "n_funds": n_funds, "n_companies": n_companies,
        "sync_log": sync, "db": str(DB_PATH),
    }


# ───────────────────── CLI ─────────────────────

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage:")
        print("  em_fund_meta.py refresh [--force]")
        print("  em_fund_meta.py lookup <code>")
        print("  em_fund_meta.py search <keyword>")
        print("  em_fund_meta.py types")
        print("  em_fund_meta.py company <id>")
        print("  em_fund_meta.py stats")
        sys.exit(0)
    cmd = sys.argv[1]
    if cmd == "refresh":
        force = "--force" in sys.argv[2:]
        print(json.dumps(refresh_all(force=force), ensure_ascii=False, indent=2))
    elif cmd == "lookup":
        code = sys.argv[2] if len(sys.argv) > 2 else ""
        r = lookup_fund(code)
        print(json.dumps(r, ensure_ascii=False, indent=2) if r else f"NOT FOUND: {code}")
    elif cmd == "search":
        kw = sys.argv[2] if len(sys.argv) > 2 else ""
        for r in search_fund_by_name(kw, limit=20):
            print(f"  {r['code']} | {r['name']:30s} | {r['fund_type']}")
    elif cmd == "types":
        for t in list_fund_types():
            print(f"  {t['type']:25s} {t['count']}")
    elif cmd == "company":
        cid = sys.argv[2] if len(sys.argv) > 2 else ""
        r = lookup_company(cid)
        print(json.dumps(r, ensure_ascii=False, indent=2) if r else f"NOT FOUND: {cid}")
    elif cmd == "stats":
        print(json.dumps(stats(), ensure_ascii=False, indent=2))
    else:
        print(f"Unknown command: {cmd}")
        sys.exit(1)
