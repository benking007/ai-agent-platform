"""Read-only, exact-filter search of the governed RMB equity universe."""
from __future__ import annotations

from fastapi import APIRouter, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from core.db_connection import get_connection
from core.db_config import is_mysql

router=APIRouter(prefix='/api/open-data/v1',tags=['open-data-source'])


@router.get('/stock/search')
def stock_search(keyword: str=Query('',max_length=80),page: int=Query(1,ge=1,le=100000),
                 page_size: int=Query(100,ge=1,le=500)):
    """Keyword is literal text, including SQL wildcard characters; no provider fetch."""
    conn=None
    try:
        conn=get_connection()
        conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
        cur=conn.cursor()
        where=("instrument_type='equity' AND governance_flag='active' AND is_index=0 "
               "AND market IN ('SH','SZ','BJ') AND currency='CNY'")
        params=()
        if keyword:
            pattern='%'+keyword.replace('!','!!').replace('%','!%').replace('_','!_')+'%'
            where+=" AND (code LIKE %s ESCAPE '!' OR name LIKE %s ESCAPE '!')"
            params=(pattern,pattern)
        cur.execute('SELECT COUNT(*) AS total FROM core_instruments WHERE '+where,params)
        total=int(cur.fetchone()['total'])
        cur.execute('SELECT symbol,code,name,market,currency FROM core_instruments WHERE '+where+
                    ' ORDER BY symbol LIMIT %s OFFSET %s',(*params,page_size,(page-1)*page_size))
        rows=[dict(row) for row in cur.fetchall()]
        return jsonable_encoder(dict(items=rows,total=total,page=page,page_size=page_size,source='core_instruments'))
    except Exception:
        return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})
    finally:
        if conn is not None:conn.close()
