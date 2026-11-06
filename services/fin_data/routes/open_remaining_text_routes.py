"""Bounded archive-only text API; no PDF download or DDL in request handling."""
import json,re
from threading import BoundedSemaphore
from fastapi import APIRouter,Request
from fastapi.responses import JSONResponse
from core.db_connection import get_connection
from core.db_config import is_mysql
from open_products.store import MODELS
from open_products import announcement_archive as archive

router=APIRouter(prefix='/api/open-data/v1/remaining-text',tags=['open-native-text'])
_SLOTS=BoundedSemaphore(2)

@router.get('/{number}')
def text_archive(number:int,request:Request):
    if number not in {169,170,222}:return JSONResponse(status_code=404,content={'error':'unknown_product'})
    if set(request.query_params)!={'query_json'} or len(request.query_params.getlist('query_json'))!=1:return JSONResponse(status_code=400,content={'error':'invalid_query'})
    raw=request.query_params['query_json']
    if len(raw.encode())>12000:return JSONResponse(status_code=400,content={'error':'query_budget'})
    try:
        query=json.loads(raw)
        if not isinstance(query,dict) or any(isinstance(query.get(key),bool) for key in ('announcementId','contentLength','pageNum','pageSize')):raise ValueError('Invalid numeric input')
        if number==222:query.setdefault('pageSize',5)
        query=MODELS['api-'+str(number)][0].model_validate(query).model_dump(mode='json',exclude_none=True)
        if number==222 and (query.get('pageSize',100)>5 or not re.fullmatch(r'\d{6}(?:\.(?:SH|SZ|BJ))?',query['stockCode'])):raise ValueError('Review selector/page')
        if number==170 and (not query['query'].strip() or len(archive.terms(query['query']))>200):raise ValueError('Empty vector query')
    except (ValueError,TypeError):return JSONResponse(status_code=400,content={'error':'invalid_query'})
    if not _SLOTS.acquire(blocking=False):return JSONResponse(status_code=503,content={'error':'source_busy'})
    conn=None
    try:
        conn=get_connection();conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
        return archive.read(conn,number,query)
    except (ValueError,LookupError,TypeError):return JSONResponse(status_code=503,content={'code':50301,'error':'archive_incomplete'})
    except Exception:return JSONResponse(status_code=503,content={'error':'source_unavailable'})
    finally:
        if conn is not None:conn.close()
        _SLOTS.release()
