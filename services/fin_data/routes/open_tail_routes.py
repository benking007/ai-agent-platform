"""Read-only source boundary for source-proven tail products."""
from __future__ import annotations

import json
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from core.db_connection import get_connection
from core.db_config import is_mysql
from open_products import tail_products

router = APIRouter(prefix='/api/open-data/v1/tail', tags=['open-data-source'])


@router.get('/{number}')
def query_tail(number: int, query_json: str = Query(..., max_length=64000)):
    if number not in tail_products.NUMBERS:
        return JSONResponse({'error': 'unknown_product'}, status_code=404)
    try:
        query = json.loads(query_json)
        tail_products.PROFILES[number]['request'].model_validate(query)
    except (ValueError, TypeError):
        return JSONResponse({'error': 'invalid_request'}, status_code=400)
    conn = None
    try:
        conn = get_connection()
        conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
        return tail_products.read(conn, number, query)
    except LookupError:
        return JSONResponse({'error': 'product_window_incomplete'}, status_code=503)
    except Exception:
        return JSONResponse({'error': 'source_integrity_or_availability'}, status_code=503)
    finally:
        if conn is not None:
            conn.close()
