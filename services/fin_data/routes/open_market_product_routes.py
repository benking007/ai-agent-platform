"""Only fixed market products are available through this local source surface."""
from __future__ import annotations

import json
from datetime import date

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse

from core import open_market_products as products

router=APIRouter(prefix='/api/open-data/v1',tags=['open-data-source'])


@router.get('/market-products/{product}')
def market_product(product: str, codes: str | None=Query(None,max_length=500),
                   start_date: date=date(2020,1,1), end_date: date | None=None,
                   page: int=Query(1,ge=1,le=100000),page_size: int=Query(100,ge=1,le=500),
                   filters: str=Query('{}',max_length=2000)):
    if product not in products.PRODUCTS and product not in {'concept_memberships','etf_roles'}:raise HTTPException(404,'Unknown fixed market product')
    try:
        selected_filters=json.loads(filters)
        if not isinstance(selected_filters,dict) or set(selected_filters)-{'cycleType','matchMode','minTrendScore','patternCodes','statusCodes','minVolumePriceScore','priceFeedbacks','minAmount','maxAmount','date','signalCodes','signalMatchMode','limitFlag','positionStatus','industryCode','industryName','conceptName','input','sortColumn','order','industryLevel','queryDate','minIndustryWeight'}:
            raise ValueError('Unsupported product filters')
        if product=='concept_memberships':
            if selected_filters or page!=1 or page_size!=100:raise ValueError('Coverage query does not accept pagination/filters')
            return products.concept_membership_evidence(codes.split(',') if codes else [],(end_date or date.today()).isoformat())
        if product=='etf_roles':
            if selected_filters or page!=1 or page_size!=100:raise ValueError('Role query does not accept pagination/filters')
            return products.fund_role_evidence(codes.split(',') if codes else [])
        return products.query(product,codes.split(',') if codes else [],start_date.isoformat(),
                              end_date.isoformat() if end_date else None,page,page_size,selected_filters)
    except products.ProductUnavailable:
        return JSONResponse(status_code=503,content={'error':'product_window_incomplete'})
    except products.ProductContractError:
        return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})
    except (ValueError,TypeError,KeyError) as exc:
        raise HTTPException(400,'Invalid product query or source value') from exc
    except Exception:
        return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})
