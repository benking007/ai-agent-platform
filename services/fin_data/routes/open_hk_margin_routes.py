"""Verified immutable HK/margin facts, no upstream calls or DDL on API requests."""
from __future__ import annotations
import json
from fastapi import APIRouter,Query
from fastapi.responses import JSONResponse
from core.db_connection import get_connection
from core.db_config import is_mysql
from open_products import hk_margin_native as native,supplementary_cache as cache
router=APIRouter(prefix='/api/open-data/v1/hk-margin-native',tags=['open-hk-margin-native'])


@router.get('/{number}')
def read(number:int,query_json:str=Query(max_length=20000)):
 conn=None
 try:
  if number not in native.NUMBERS:raise ValueError('Unsupported product')
  query=json.loads(query_json);query=cache.validate_query(number,query)
  conn=get_connection();conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
  result=cache.read(conn,number,query)
  result['source']='native_hk_margin_v1'
  return result
 except (ValueError,TypeError,KeyError):return JSONResponse(status_code=400,content={'error':'invalid_product_query'})
 except LookupError:return JSONResponse(status_code=503,content={'code':50301,'error':'product_window_incomplete'})
 except Exception:return JSONResponse(status_code=503,content={'error':'verified_product_unavailable'})
 finally:
  if conn is not None:conn.close()
