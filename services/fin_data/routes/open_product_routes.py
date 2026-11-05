"""No online collection or writes; exact reviewed publication serving."""
from __future__ import annotations

import json
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from core.db_connection import get_connection
from core.db_config import is_mysql
from open_products.store import ENTRIES, read
from open_products.store import MODELS

router = APIRouter(prefix="/api/open-data/v1/products", tags=["open-data-source"])


@router.get("/query/{api_id}")
def query_product(api_id: str, query: str = Query(..., max_length=20000)):
    if api_id not in ENTRIES:
        return JSONResponse(status_code=404, content={"error": "unknown_product"})
    conn = None
    try:
        payload = json.loads(query)
        if not isinstance(payload, dict):
            raise ValueError("object required")
        payload=MODELS[api_id][0].model_validate(payload).model_dump(mode="json",exclude_none=True)
    except ValueError:
        return JSONResponse(status_code=400,content={"error":"invalid_product_query"})
    try:
        conn = get_connection()
        conn.execute("START TRANSACTION READ ONLY" if is_mysql() else "BEGIN")
        return read(conn, api_id, payload)
    except LookupError:
        return JSONResponse(status_code=503, content={"code":50301,"error":"product_window_incomplete"})
    except Exception:
        return JSONResponse(status_code=503, content={"error":"data_source_unavailable"})
    finally:
        if conn is not None:
            conn.close()
