"""Read-only, finite official issuer disclosure event products."""
import json
from fastapi import APIRouter,HTTPException,Query
from fastapi.responses import JSONResponse
from core import open_market_disclosures as events
from core import open_market_products as market

router=APIRouter(prefix='/api/open-data/v1/market-events',tags=['open-data-source'])


@router.get('/{number}')
def query(number:int,query_json:str=Query(max_length=4000)):
    if number not in events.PROFILES:raise HTTPException(404,'Unknown fixed issuer product')
    try:return events.query(number,json.loads(query_json))
    except market.ProductUnavailable:return JSONResponse(status_code=503,content={'error':'product_window_incomplete'})
    except (ValueError,TypeError):raise HTTPException(400,'Invalid issuer query')
    except Exception:return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})
