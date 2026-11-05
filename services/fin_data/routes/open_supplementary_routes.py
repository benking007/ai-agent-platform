"""Strict read-only native supplementary products; no collectors or migrations."""
from __future__ import annotations

import json
from threading import BoundedSemaphore
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import JSONResponse
from core.db_connection import get_connection
from core.db_config import is_mysql
from open_products import supplementary_cache as cache

router = APIRouter(prefix='/api/open-data/v1/supplementary', tags=['open-supplementary'])
NATIVE = cache.NUMBERS
_READ_SLOTS=BoundedSemaphore(4)


@router.get('/{number}')
def query_native(number: int, request: Request):
    if number not in NATIVE:
        raise HTTPException(404, 'Unsupported supplementary product')
    if set(request.query_params) != {'query_json'} or len(request.query_params.getlist('query_json')) != 1:
        raise HTTPException(400, 'Provide exactly one query_json')
    text = request.query_params['query_json']
    if len(text.encode()) > 12000:
        raise HTTPException(400, 'Oversized query')
    conn = None
    try:
        query = json.loads(text)
        if not isinstance(query, dict):
            raise ValueError('Object query required')
        # Validate before acquiring any database resource.
        cache.validate_query(number, query)
    except (ValueError, TypeError):
        return JSONResponse(status_code=400, content={'error':'invalid_product_query'})
    if not _READ_SLOTS.acquire(blocking=False):
        return JSONResponse(status_code=503,content={'error':'source_busy'})
    try:
        conn = get_connection()
        conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
        return cache.read(conn, number, query)
    except (ValueError, TypeError, LookupError):
        return JSONResponse(status_code=503, content={'code':50301,'error':'product_window_incomplete'})
    except Exception:
        return JSONResponse(status_code=503, content={'error':'data_source_unavailable'})
    finally:
        if conn is not None:
            conn.close()
        _READ_SLOTS.release()
