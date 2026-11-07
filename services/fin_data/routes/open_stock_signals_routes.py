"""Immutable local money flow/ESG producer facts, never on-request collection."""
from __future__ import annotations
import json
from fastapi import APIRouter,Query
from fastapi.responses import JSONResponse
from core.db_connection import get_connection
from core.db_config import is_mysql
from open_products import stock_signals_native as native,supplementary_cache as cache
router=APIRouter(prefix='/api/open-data/v1/stock-signals-native',tags=['open-stock-signals'])


@router.get('/{number}')
def read(number:int,query_json:str=Query(max_length=20000)):
 conn=None
 try:
  q=native.validate_query(number,json.loads(query_json));conn=get_connection()
  conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
  result=None
  if number==31:
   from open_products.stock_flow_market import read as global_flow
   result=global_flow(conn,q)
  if result is None:result=cache.read(conn,number,q)
  result['source']='native_stock_signals_v1';return result
 except (ValueError,TypeError,KeyError):return JSONResponse(status_code=400,content={'error':'invalid_stock_signal_query'})
 except LookupError:return JSONResponse(status_code=503,content={'code':50301,'error':'product_window_incomplete'})
 except Exception:return JSONResponse(status_code=503,content={'error':'verified_stock_signal_unavailable'})
 finally:
  if conn is not None:conn.close()
