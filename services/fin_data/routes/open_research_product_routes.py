"""Bounded, archive-only native research and exact entity-news products."""
from __future__ import annotations
import json,re
from threading import BoundedSemaphore
from fastapi import APIRouter,Request
from fastapi.responses import JSONResponse
from core.db_connection import get_connection
from core.db_config import is_mysql
from open_products.store import MODELS
from open_products import research_native as native,research_archive as archive

router=APIRouter(prefix='/api/open-data/v1/research-products',tags=['open-native-research'])
SLOTS=BoundedSemaphore(2)

@router.get('/{number}')
def research(number:int,request:Request):
    if number not in {161,164,165,166,167}:return JSONResponse(status_code=404,content={'error':'unknown_product'})
    conn=None;acquired=False
    try:
        if set(request.query_params)!={'query_json'} or len(request.query_params.getlist('query_json'))!=1:raise ValueError('Query shape')
        raw=request.query_params['query_json']
        if len(raw.encode())>12000:raise ValueError('Query budget')
        query=json.loads(raw)
        if not isinstance(query,dict) or any(isinstance(query.get(k),bool) for k in ('pageNum','pageSize','institutionCode','sentiment','minRelevance')):raise ValueError('Boolean numeric filter')
        query=MODELS['api-'+str(number)][0].model_validate(query).model_dump(mode='json',exclude_none=True)
        if number==165:
            if not query['query'].strip() or len(archive.terms(query['query']))>200:raise ValueError('Sparse query budget')
        elif not re.fullmatch(r'\d{6}(?:\.(?:SH|SZ|BJ))?',query.get('stockCode','')):raise ValueError('Governed stockCode required')
        acquired=SLOTS.acquire(blocking=False)
        if not acquired:return JSONResponse(status_code=503,content={'error':'source_busy'})
        conn=get_connection();conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
        if number!=165:return native.read(conn,number,query)
        result=archive.read(conn,170,query)
        items=[dict(reportId=row['reportId'],pubDate=row['publishDate'],chunk=row['chunk'],blockStart=row['blockStart'],blockEnd=row['blockEnd'],position=row['position']) for row in result['items']]
        return dict(source='native_research_v1',product=number,items=items,total=len(items),page=1,page_size=100,methods=['pdf-native-char-ngram-tf-cosine-v1'])
    except ValueError:return JSONResponse(status_code=400,content={'error':'invalid_research_query'})
    except (LookupError,TypeError):return JSONResponse(status_code=503,content={'code':50301,'error':'research_source_incomplete'})
    except Exception:return JSONResponse(status_code=503,content={'code':50301,'error':'research_source_unavailable'})
    finally:
        if conn is not None:conn.close()
        if acquired:SLOTS.release()
