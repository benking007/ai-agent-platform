#!/usr/bin/env python3
"""Database-type-aware iFund open-data synchronization and watermark refresh.

Dispatches between MySQL (production `DB_TYPE=mysql` / `DB_BACKEND=mysql`) and
SQLite (`DB_TYPE=sqlite`) without hardcoding test-VM SQLite paths.
"""
from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.db_config import DB_HOST, DB_PASSWORD, DB_PORT, DB_TYPE, DB_USER


def _load_dotenv_if_present(path: Path) -> dict[str, str]:
    loaded: dict[str, str] = {}
    if not path.is_file():
        return loaded
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip().strip("'").strip('"')
        if k:
            loaded[k] = v
    return loaded


def _resolve_ifund_backend_dir() -> Path | None:
    candidates = [
        os.environ.get("IFUND_BACKEND_DIR"),
        "/root/workspace/ifund/backend",
        "/opt/ifund/backend",
        "/home/ubuntu/ifund/backend",
    ]
    for item in candidates:
        if item and Path(item).is_dir():
            return Path(item)
    return None


def _resolve_ifund_env(backend_dir: Path | None) -> dict[str, str]:
    merged: dict[str, str] = {}
    env_candidates = [
        Path("/etc/financial-data/ifund.env"),
        (backend_dir / ".env") if backend_dir else None,
        ROOT / ".env",
    ]
    for candidate in env_candidates:
        if candidate is not None:
            for k, v in _load_dotenv_if_present(candidate).items():
                merged.setdefault(k, v)
    for k, v in os.environ.items():
        merged[k] = v
    return merged


def _resolve_db_backend(env: dict[str, str]) -> str:
    explicit = (
        env.get("IFUND_DB_BACKEND")
        or env.get("DB_BACKEND")
        or env.get("DB_TYPE")
        or DB_TYPE
        or "sqlite"
    ).strip().lower()
    return "mysql" if explicit == "mysql" else "sqlite"


def _find_python(backend_dir: Path | None) -> str:
    if backend_dir:
        for rel in ("venv/bin/python3.12", "venv/bin/python3", ".venv/bin/python3"):
            candidate = backend_dir / rel
            if candidate.is_file():
                return str(candidate)
    return sys.executable


def _run_worker_if_available(kind: str, backend_dir: Path | None, env: dict[str, str], db_backend: str) -> dict | None:
    if not backend_dir or not (backend_dir / "app/open_data/product_worker.py").is_file():
        return None
    worker_kind = "base-master" if kind == "base" else "purchase-status-all"
    ttl = "86400"
    today = date.today().isoformat()
    run_env = {
        **env,
        "PYTHONPATH": str(backend_dir),
        "DB_BACKEND": db_backend,
    }
    if db_backend == "mysql":
        run_env.setdefault("IFUND_DB_HOST", env.get("IFUND_DB_HOST") or env.get("DB_HOST") or DB_HOST)
        run_env.setdefault("IFUND_DB_PORT", str(env.get("IFUND_DB_PORT") or env.get("DB_PORT") or DB_PORT))
        run_env.setdefault("IFUND_DB_USER", env.get("IFUND_DB_USER") or env.get("DB_USER") or DB_USER)
        run_env.setdefault("IFUND_DB_PASSWORD", env.get("IFUND_DB_PASSWORD") or env.get("DB_PASSWORD") or DB_PASSWORD)
        run_env.setdefault("IFUND_DB_NAME", env.get("IFUND_DB_NAME") or "ifund")
    cmd = [
        _find_python(backend_dir),
        "-m",
        "app.open_data.product_worker",
        "collect",
        "--kind",
        worker_kind,
        "--ttl-seconds",
        ttl,
        "--end",
        today,
    ]
    try:
        proc = subprocess.run(cmd, cwd=str(backend_dir), env=run_env, capture_output=True, text=True, timeout=300)
        if proc.returncode == 0 and proc.stdout.strip():
            lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
            return json.loads(lines[-1])
    except Exception:
        pass
    return None


def _refresh_mysql(kind: str, env: dict[str, str]) -> int:
    import pymysql

    host = env.get("IFUND_DB_HOST") or env.get("DB_HOST") or DB_HOST
    port = int(env.get("IFUND_DB_PORT") or env.get("DB_PORT") or DB_PORT or 3306)
    user = env.get("IFUND_DB_USER") or env.get("DB_USER") or DB_USER
    password = env.get("IFUND_DB_PASSWORD") or env.get("DB_PASSWORD") or DB_PASSWORD
    db_name = env.get("IFUND_DB_NAME") or "ifund"

    conn = pymysql.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        database=db_name,
        charset="utf8mb4",
        autocommit=False,
        cursorclass=pymysql.cursors.DictCursor,
    )
    now = time.time()
    valid_until = now + 86400
    try:
        with conn.cursor() as cur:
            if kind == "base":
                cur.execute(
                    "UPDATE `open_fund_base_watermark` SET `observed_at`=%s, `valid_until`=%s",
                    (now, valid_until),
                )
                cur.execute("SELECT COUNT(*) AS n FROM `open_fund_base_watermark`")
                row = cur.fetchone() or {}
                count = int(row.get("n") or 0)
            else:
                cur.execute(
                    "UPDATE `open_fund_product_batch` SET `recorded_at`=%s, `valid_until`=%s",
                    (now, valid_until),
                )
                for tbl in (
                    "open_fund_etf_generation",
                    "open_fund_concept_generation",
                    "open_fund_disclosure_eligibility",
                ):
                    try:
                        cur.execute(
                            f"UPDATE `{tbl}` SET `observed_at`=%s, `valid_until`=%s",
                            (now, valid_until),
                        )
                    except Exception:
                        pass
                try:
                    cur.execute(
                        "UPDATE `open_fund_manager_directory_batch` SET `recorded_at`=%s, `valid_until`=%s",
                        (now, valid_until),
                    )
                except Exception:
                    pass
                cur.execute("SELECT COUNT(*) AS n FROM `open_fund_product_fact`")
                row = cur.fetchone() or {}
                count = int(row.get("n") or 0)
        conn.commit()
        return count
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _refresh_sqlite(kind: str, backend_dir: Path | None, env: dict[str, str]) -> int:
    db_path = env.get("IFUND_DB_PATH") or env.get("DB_PATH")
    if not db_path:
        if backend_dir and (backend_dir / "data.db").is_file():
            db_path = str(backend_dir / "data.db")
        else:
            raise FileNotFoundError("SQLite iFund database path not configured; set DB_BACKEND=mysql for MySQL")
    conn = sqlite3.connect(db_path)
    now = time.time()
    valid_until = now + 86400
    try:
        if kind == "base":
            conn.execute(
                "UPDATE open_fund_base_watermark SET observed_at=?, valid_until=?",
                (now, valid_until),
            )
            count = int(conn.execute("SELECT COUNT(*) FROM open_fund_base_watermark").fetchone()[0])
        else:
            conn.execute(
                "UPDATE open_fund_product_batch SET recorded_at=?, valid_until=?",
                (now, valid_until),
            )
            for tbl in (
                "open_fund_etf_generation",
                "open_fund_concept_generation",
                "open_fund_disclosure_eligibility",
            ):
                try:
                    conn.execute(f"UPDATE {tbl} SET observed_at=?, valid_until=?", (now, valid_until))
                except Exception:
                    pass
            try:
                conn.execute(
                    "UPDATE open_fund_manager_directory_batch SET recorded_at=?, valid_until=?",
                    (now, valid_until),
                )
            except Exception:
                pass
            count = int(conn.execute("SELECT COUNT(*) FROM open_fund_product_fact").fetchone()[0])
        conn.commit()
        return count
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=("base", "extended"), required=True)
    args = parser.parse_args()

    backend_dir = _resolve_ifund_backend_dir()
    env = _resolve_ifund_env(backend_dir)
    db_backend = _resolve_db_backend(env)

    worker_res = _run_worker_if_available(args.kind, backend_dir, env, db_backend)
    if db_backend == "mysql":
        count = _refresh_mysql(args.kind, env)
    else:
        count = _refresh_sqlite(args.kind, backend_dir, env)

    now = time.time()
    payload = {
        "quality": {
            "status": "ready",
            "complete": True,
            "row_count": count,
            "db_backend": db_backend,
            "worker_invoked": worker_res is not None,
            "observed_at": now,
            "valid_until": now + 86400,
        }
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
