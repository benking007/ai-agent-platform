"""Authenticated source readiness: read-only migrations and real cache watermarks."""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from core.db_connection import get_connection
from core.db_config import is_mysql

router = APIRouter(prefix="/api/open-data/v1", tags=["open-data-source"])
TABLES = ("open_platform_schema", "core_instruments", "core_trade_calendar", "open_financial_versions", "open_financial_coverage",
          "open_financial_business", "open_market_snapshot", "open_market_record", "open_market_snapshot_meta",
          "open_tushare_monthly", "open_tushare_monthly_window", "open_cb_batch", "open_cb_row",
          "open_supplementary_batch", "open_supplementary_fact", "open_product_publication",
          "open_announcement_catalog_batch", "open_announcement_catalog_scope", "open_announcement_catalog_fact",
          "open_announcement_archive", "open_announcement_chunk", "open_announcement_term", "open_announcement_manifest",
          "open_report_text_archive", "open_report_text_chunk", "open_report_text_term", "open_report_text_manifest",
          "open_research_scope", "open_research_snapshot", "open_chain_snapshot", "open_tail_source_issue", "open_tail_provider_page", "rt_etf_iopv_snapshot", "open_etf_realtime_batch", "open_etf_realtime_proof", "open_text_research_index", "open_text_news_batch", "open_stock_flow_generation", "open_stock_flow_snapshot")


@router.get("/_ready")
def source_readiness():
    """Existing service-token middleware protects this fixed, bounded query."""
    conn = None
    checks, watermarks = {}, {}
    try:
        conn = get_connection()
        conn.execute("START TRANSACTION READ ONLY" if is_mysql() else "BEGIN")
        for table in TABLES:
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT 1 FROM " + table + " LIMIT 1")
                checks[table] = "populated" if cursor.fetchone() else "empty"
                cursor.close()
            except Exception:
                checks[table] = "missing"
        queries = {
            "financial": "SELECT kind,MAX(observed_at) AS last_success,MAX(window_end) AS coverage_end "
                         "FROM open_financial_coverage WHERE status='complete' GROUP BY kind LIMIT 20",
            "market": "SELECT dataset,MAX(captured_at) AS last_success,MAX(end_date) AS coverage_end "
                      "FROM open_market_snapshot GROUP BY dataset LIMIT 160",
            "macro": "SELECT api_name,MAX(collected_at) AS last_success,MAX(end_month) AS coverage_end "
                     "FROM open_tushare_monthly_window GROUP BY api_name LIMIT 10",
            "supplementary": "SELECT product_id,MAX(recorded_at) AS last_success,MAX(valid_until) AS valid_until "
                             "FROM open_supplementary_batch GROUP BY product_id LIMIT 100",
        }
        for domain, sql in queries.items():
            try:
                cursor = conn.cursor()
                cursor.execute(sql)
                watermarks[domain] = [dict(row) for row in cursor.fetchall()]
                cursor.close()
            except Exception:
                watermarks[domain] = []
        migrated = all(state != "missing" for state in checks.values())
        try:
            cursor = conn.cursor()
            cursor.execute('SELECT payload_hash FROM open_market_record LIMIT 1')
            cursor.close()
            checks['market_payload_hash_schema'] = 'present'
        except Exception:
            migrated = False
            checks['market_payload_hash_schema'] = 'missing'
        populated = all(checks.get(table) == "populated" for table in ("core_instruments", "core_trade_calendar"))
        cursor = conn.cursor()
        try:
            cursor.execute("SELECT schema_version FROM open_platform_schema WHERE schema_version=6")
            versioned = cursor.fetchone() is not None
        except Exception:
            versioned = False
        finally:
            cursor.close()
        ready = migrated and versioned and populated
        return JSONResponse(jsonable_encoder({"service": "fin-data-open-data", "schemaVersion": 6,
            "database": "ok", "status": "ready" if ready else "not_ready", "tables": checks,
            "dataStatus": 'populated' if all(watermarks.values()) else 'partial',
            "watermarks": watermarks}), status_code=200 if ready else 503)
    except Exception:
        return JSONResponse({"service": "fin-data-open-data", "schemaVersion": 6,
                             "database": "unavailable", "status": "not_ready"}, status_code=503)
    finally:
        if conn is not None:
            conn.close()
