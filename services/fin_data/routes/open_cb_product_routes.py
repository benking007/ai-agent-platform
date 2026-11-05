"""Read-only convertible-bond mirror products; no synchronous provider calls."""
from __future__ import annotations
from datetime import date
import re
from fastapi import APIRouter,Query
from fastapi.responses import JSONResponse
from core.db_connection import get_connection
from core.db_config import is_mysql
from open_products.cb_cache import read
router=APIRouter(prefix='/api/open-data/v1/cb-mirror',tags=['open-data-source'])


@router.get('/{kind}')
def convertible(kind:str,codes:str=Query(...,max_length=400),start_date:date|None=None,end_date:date|None=None,
                page:int=Query(1,ge=1,le=100000),page_size:int=Query(100,ge=1,le=500)):
    if start_date and end_date and start_date>end_date:return JSONResponse(status_code=400,content={'error':'invalid_window'})
    selected=codes.split(',')
    if len(selected)>20 or len(set(selected))!=len(selected) or any(not re.fullmatch(r'\d{6}(?:\.(SH|SZ))?',code) for code in selected):
        return JSONResponse(status_code=400,content={'error':'invalid_selector'})
    conn=None
    try:
        conn=get_connection();conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
        return read(conn,kind,codes.split(','),start_date.isoformat() if start_date else None,end_date.isoformat() if end_date else None,page,page_size)
    except LookupError:return JSONResponse(status_code=503,content={'code':50301,'error':'product_window_incomplete'})
    except Exception as exc:
        if (getattr(exc,'args',()) and exc.args[0]==1146) or 'no such table: open_cb_' in str(exc):
            return JSONResponse(status_code=503,content={'code':50301,'error':'product_window_incomplete'})
        return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})
    finally:
        if conn is not None:conn.close()
