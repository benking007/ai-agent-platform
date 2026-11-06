"""Finite read-only original CLS website cache; source middleware authenticates."""
import json
from fastapi import APIRouter,HTTPException,Query
from fastapi.responses import JSONResponse
from core import open_cls_market as cls,open_market_products as market
router=APIRouter(prefix='/api/open-data/v1/cls-market',tags=['open-data-source'])


@router.get('/memberships')
def memberships(codes:str=Query(max_length=500)):
    try:return cls.memberships(codes.split(','))
    except market.ProductUnavailable:return JSONResponse(status_code=503,content={'error':'product_window_incomplete'})
    except (ValueError,TypeError):raise HTTPException(400,'Invalid CLS stock scope')
    except Exception:return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})


@router.get('/{number}')
def quote(number:int,query_json:str=Query(max_length=4000)):
    if number not in {124,127,130}:raise HTTPException(404,'Unknown CLS quote product')
    try:return cls.query(number,json.loads(query_json))
    except market.ProductUnavailable:return JSONResponse(status_code=503,content={'error':'product_window_incomplete'})
    except (ValueError,TypeError):raise HTTPException(400,'Invalid CLS quote scope')
    except Exception:return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})
