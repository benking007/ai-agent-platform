"""Read-only native issuer relationship and official LME stock products."""
from __future__ import annotations
import json
from fastapi import APIRouter,Request
from fastapi.responses import JSONResponse
from core.db_connection import get_connection
from core.db_config import is_mysql
from open_products.store import MODELS
from open_products import chain_native as chain,lme_native as lme,supplementary_cache as cache
router=APIRouter(prefix='/api/open-data/v1/chain-native',tags=['open-native-chain'])

@router.get('/{number}')
def read(number:int,request:Request):
 if number not in {278,279,280,289}:return JSONResponse(status_code=404,content={'error':'unknown_product'})
 conn=None
 try:
  if set(request.query_params)!={'query_json'} or len(request.query_params.getlist('query_json'))!=1:raise ValueError('Query shape')
  raw=request.query_params['query_json']
  if len(raw.encode())>12000:raise ValueError('Query budget')
  query=json.loads(raw)
  if not isinstance(query,dict) or any(isinstance(query.get(k),bool) for k in ('pageNum','pageSize')):raise ValueError('Boolean page')
  query=MODELS['api-'+str(number)][0].model_validate(query).model_dump(mode='json',exclude_none=True)
  if number==289:query=cache.validate_query(289,query)
  conn=get_connection();conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
  return cache.read(conn,289,query) if number==289 else chain.read(conn,number,query)
 except ValueError:return JSONResponse(status_code=400,content={'error':'invalid_chain_query'})
 except (LookupError,TypeError):return JSONResponse(status_code=503,content={'code':50301,'error':'native_chain_incomplete'})
 except Exception:return JSONResponse(status_code=503,content={'code':50301,'error':'native_source_unavailable'})
 finally:
  if conn is not None:conn.close()
