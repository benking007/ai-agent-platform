"""Only fixed original-forecast consensus methods are exposed."""
import json
from threading import BoundedSemaphore
from fastapi import APIRouter,HTTPException,Query
from fastapi.responses import JSONResponse
from core.db_connection import get_connection
from core import open_market_consensus as consensus,open_market_products as market
router=APIRouter(prefix='/api/open-data/v1/market-consensus',tags=['open-data-source'])
_SLOTS=BoundedSemaphore(2)


@router.get('/{number}')
def query(number:int,query_json:str=Query(max_length=4000)):
    if number not in {282,283,284,285}:raise HTTPException(404,'Unknown fixed consensus product')
    if not _SLOTS.acquire(blocking=False):return JSONResponse(status_code=503,content={'error':'source_busy'})
    conn=None
    try:
        conn=get_connection()
        return consensus.query(conn,number,json.loads(query_json))
    except (LookupError,market.ProductUnavailable):return JSONResponse(status_code=503,content={'error':'product_window_incomplete'})
    except (ValueError,TypeError):raise HTTPException(400,'Invalid consensus request or source')
    except Exception:return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})
    finally:
        if conn is not None:conn.close()
        _SLOTS.release()
