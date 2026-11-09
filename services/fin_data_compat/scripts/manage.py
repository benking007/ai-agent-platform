#!/usr/bin/env python3
"""Explicit local operator commands. No public bootstrap or admin endpoint."""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _prepare_operator_env() -> None:
    """Load fin_data_compat/.env (if present) and fall back to DB_TYPE/DB_* when running under cron."""
    for env_path in (ROOT / ".env", ROOT.parent / "fin_data/.env"):
        if not env_path.is_file():
            continue
        for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k = k.strip()
            v = v.strip().strip("'").strip('"')
            if k and k not in os.environ:
                os.environ[k] = v
    if "COMPAT_DB_ENGINE" not in os.environ:
        db_type = (os.environ.get("DB_TYPE") or os.environ.get("DB_BACKEND") or "").strip().lower()
        if db_type in {"mysql", "sqlite"}:
            os.environ["COMPAT_DB_ENGINE"] = db_type
    if os.environ.get("COMPAT_DB_ENGINE") == "mysql":
        os.environ.setdefault("COMPAT_AUTO_MIGRATE", "0")
        for compat_key, fallback_key in (
            ("COMPAT_DB_HOST", "DB_HOST"),
            ("COMPAT_DB_PORT", "DB_PORT"),
            ("COMPAT_DB_USER", "DB_USER"),
            ("COMPAT_DB_PASSWORD", "DB_PASSWORD"),
        ):
            if not os.environ.get(compat_key) and os.environ.get(fallback_key):
                os.environ[compat_key] = os.environ[fallback_key]
        if not os.environ.get("COMPAT_DB_NAME"):
            # Auto-detect the compat MySQL database schema (fin_data_open / financial_open_platform)
            chosen = "fin_data_open"
            try:
                import pymysql
                conn = pymysql.connect(
                    host=os.environ.get("COMPAT_DB_HOST", "127.0.0.1"),
                    port=int(os.environ.get("COMPAT_DB_PORT", "3306")),
                    user=os.environ.get("COMPAT_DB_USER", ""),
                    password=os.environ.get("COMPAT_DB_PASSWORD", ""),
                    charset="utf8mb4",
                )
                try:
                    with conn.cursor() as cur:
                        cur.execute("SHOW DATABASES")
                        dbs = {row[0] for row in cur.fetchall()}
                        for candidate in ("fin_data_open", "financial_open_platform", os.environ.get("DB_NAME", "")):
                            if candidate and candidate in dbs:
                                chosen = candidate
                                break
                finally:
                    conn.close()
            except Exception:
                pass
            os.environ["COMPAT_DB_NAME"] = chosen
    else:
        db_name = os.environ.get("COMPAT_DB_NAME", "data/platform.sqlite3")
        if not Path(db_name).is_absolute():
            os.environ["COMPAT_DB_NAME"] = str(ROOT / db_name)


from compat.config import Settings
from compat.store import Store


def main():
    _prepare_operator_env()
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="Create the platform's own schema using configured DB credentials")
    account = commands.add_parser("account", help="Set quota and account availability by stable principal ID")
    account.add_argument("principal_id")
    account.add_argument("--daily-limit", type=int)
    account.add_argument("--enabled", choices=("0", "1"))
    account.add_argument("--max-level", type=int, choices=range(1,6))
    account.add_argument("--daily-units", type=int)
    scopes=commands.add_parser("key-scopes",help="Restrict an owned key to stable api-NNN IDs; all removes restriction")
    scopes.add_argument("principal_id")
    scopes.add_argument("key_id")
    scopes.add_argument("scopes",nargs="*",help="api-NNN list, or all; no values means deny all")
    product=commands.add_parser("product-policy",help="Set an API's integer units and emergency availability")
    product.add_argument("reference_id")
    product.add_argument("--units",type=int,required=True)
    product.add_argument("--enabled",choices=("0","1"),default="1")
    commands.add_parser("export", help="Export the active public OpenAPI and catalog to stdout")
    prune = commands.add_parser("prune-diagnostics", help="Delete old raw traces; preserve cumulative metrics")
    prune.add_argument("--days", type=int, default=30)
    args = parser.parse_args()
    settings = Settings.from_env()
    if args.command == "export":
        from compat.main import create_app
        from compat.registry import catalog
        app = create_app(settings)
        print(json.dumps({"openapi": app.openapi(), "catalog": catalog()}, ensure_ascii=False, indent=2))
        return
    store = Store(settings)
    if args.command == "migrate":
        store.initialize()
        print("Platform schema is ready")
        return
    if args.command == "prune-diagnostics":
        store.prune_diagnostics(args.days)
        print("Expired raw diagnostic traces removed; cumulative metrics retained")
        return
    if args.command == "product-policy":
        from compat.registry import reference
        if args.reference_id not in {x["id"] for x in reference()["operations"]} or not 1<=args.units<=100000:
            parser.error("valid api-NNN and 1..100000 units required")
        with store.transaction() as conn:
            conn.execute("DELETE FROM operation_policies WHERE reference_id=?",(args.reference_id,))
            conn.execute("INSERT INTO operation_policies(reference_id,units,enabled) VALUES(?,?,?)",(args.reference_id,args.units,int(args.enabled)))
        print("Product policy updated")
        return
    if args.command == "key-scopes":
        from compat.registry import reference
        if args.scopes != ["all"] and not set(args.scopes)<={x["id"] for x in reference()["operations"]}:
            parser.error("scopes must be stable api-NNN IDs or all")
        with store.transaction() as conn:
            store._principal(conn,args.principal_id)
            if not conn.execute("SELECT id FROM api_keys WHERE id=? AND principal_id=?",(args.key_id,args.principal_id)).fetchone():
                parser.error("owned key not found")
            conn.execute("DELETE FROM key_policies WHERE key_id=?",(args.key_id,))
            if args.scopes != ["all"]:
                conn.execute("INSERT INTO key_policies(key_id,scopes_json) VALUES(?,?)",(args.key_id,json.dumps(sorted(set(args.scopes)))))
        print("Key scopes updated")
        return
    if args.daily_limit is not None and args.daily_limit < 1:
        parser.error("daily limit must be positive")
    if args.daily_units is not None and args.daily_units<1:
        parser.error("daily units must be positive")
    if all(x is None for x in (args.daily_limit,args.enabled,args.max_level,args.daily_units)):
        parser.error("provide an account policy option")
    with store.transaction() as conn:
        row = conn.execute("SELECT id FROM principals WHERE id=?", (args.principal_id,)).fetchone()
        if row is None:
            parser.error("principal does not exist")
        if args.daily_limit is not None:
            conn.execute("UPDATE principals SET daily_limit=? WHERE id=?", (args.daily_limit, args.principal_id))
        if args.enabled is not None:
            conn.execute("UPDATE principals SET enabled=? WHERE id=?", (int(args.enabled), args.principal_id))
        if args.max_level is not None or args.daily_units is not None:
            principal=conn.execute("SELECT daily_limit FROM principals WHERE id=?",(args.principal_id,)).fetchone()
            current=conn.execute("SELECT max_level,daily_units FROM principal_policies WHERE principal_id=?",(args.principal_id,)).fetchone()
            level=args.max_level if args.max_level is not None else current["max_level"] if current else 5
            units=args.daily_units if args.daily_units is not None else current["daily_units"] if current else principal["daily_limit"]
            conn.execute("DELETE FROM principal_policies WHERE principal_id=?",(args.principal_id,))
            conn.execute("INSERT INTO principal_policies(principal_id,max_level,daily_units) VALUES(?,?,?)",(args.principal_id,level,units))
    print("Account policy updated")


if __name__ == "__main__":
    main()
