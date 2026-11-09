"""Bounded multi-security reads share one read-only database snapshot."""
from __future__ import annotations
import re
from fastapi import HTTPException
from fastapi.responses import JSONResponse


def selectors(single, multiple):
    if (single is None)==(multiple is None):
        raise HTTPException(400,'Provide exactly one stock_code or stock_codes')
    values=multiple.split(',') if multiple is not None else [single]
    if (not 1<=len(values)<=20 or len(set(values))!=len(values)
            or any(not isinstance(value,str) or not re.fullmatch(r'[0-9]{6}(?:\.(?:SH|SZ|BJ))?',value) for value in values)
            or len({value.upper() for value in values})!=len(values)
            or any(v.split('.')[0] in {x for x in values if '.' not in x} for v in values if '.' in v)):
        raise HTTPException(400,'Provide one to twenty distinct A-share roles')
    return values


def combine(codes, read, page, page_size):
    result=[]; symbols=[]; first=None; caches={}
    for code in codes:
        body=read(code)
        if isinstance(body,JSONResponse):return body
        if (not isinstance(body,dict) or body.get('total')!=len(body.get('items',[]))
                or (not body['items'] and len(codes)>1)):
            raise LookupError('Every selected security must have complete financial facts')
        symbol=body.get('symbol') or (body['items'][0].get('ts_code') if body['items'] else None)
        if not isinstance(symbol,str) or symbol.split('.')[0]!=code.split('.')[0] or ('.' in code and symbol!=code):
            raise ValueError('Financial batch security mismatch')
        if symbol in symbols:raise HTTPException(400,'Duplicate resolved security')
        first=first or body; symbols.append(symbol);result.extend(body['items'])
        if body.get('cache') is not None:caches[symbol]=body['cache']
        if len(result)>20000:raise LookupError('Financial batch physical row budget exceeded')
    result.sort(key=lambda row:(row.get('stockCode') or row.get('ts_code'),
                               str(row.get('reportPeriodEnd') or row.get('reportDate') or row.get('end_date') or ''),
                               str(row.get('publishDate') or row.get('publish_date') or ''),str(row.get('isAdjusted',''))))
    offset=(page-1)*page_size
    return {**first,'symbol':symbols[0] if len(symbols)==1 else None,'symbols':symbols,
            'items':result[offset:offset+page_size],'total':len(result),'page':page,'page_size':page_size,
            **({'member_caches':caches} if len(symbols)>1 and caches else {})}
