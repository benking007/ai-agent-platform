"""Verified convertible-only subsets, backed by atomic offline Tushare batches."""
from datetime import date
import json
from pydantic import Field,model_validator
from .catalog_source import reference_catalog
from .contracts import PageRequest
from .reference_models import compile_model
from .errors import APIError


class ConvertibleRequest(PageRequest):
    cbCode:str|None=Field(None,pattern=r'^\d{6}(?:\.(SH|SZ))?$')
    cbCodes:list[str]|None=Field(None,min_length=1,max_length=20)
    @model_validator(mode='after')
    def selector(self):
        if (self.cbCode is None)==(self.cbCodes is None):raise ValueError('single or batch required')
        values=self.cbCodes or [self.cbCode]
        import re
        if len(set(values))!=len(values) or any(not re.fullmatch(r'\d{6}(?:\.(SH|SZ))?',value) for value in values):raise ValueError('invalid convertible codes')
        return self


class ConvertibleWindow(ConvertibleRequest):
    beginDate:date
    endDate:date
    @model_validator(mode='after')
    def window(self):
        if self.beginDate>self.endDate:raise ValueError('reversed dates')
        return self


class BondWindow(PageRequest):
    bondCode:str|None=Field(None,pattern=r'^\d{6}(?:\.(SH|SZ))?$')
    bondCodes:list[str]|None=Field(None,min_length=1,max_length=20)
    beginDate:date|None=None
    endDate:date|None=None
    @model_validator(mode='after')
    def selector(self):
        if (self.bondCode is None)==(self.bondCodes is None):raise ValueError('single or batch required')
        values=self.bondCodes or [self.bondCode]
        import re
        if len(set(values))!=len(values) or any(not re.fullmatch(r'\d{6}(?:\.(SH|SZ))?',value) for value in values):raise ValueError('convertible-only supported subset')
        if self.beginDate and self.endDate and self.beginDate>self.endDate:raise ValueError('reversed dates')
        return self


SPEC={290:('basic',ConvertibleRequest,{'cbCode','cbName','cbFullName','stockCode','stockName','exchange','maturityYears','parValue','issueSize','valueDate','maturityDate','listDate','delistDate','cbType'}),
      292:('coupons',BondWindow,{'bondCode','paymentFrequency','periodStartDate','periodEndDate','couponRate'}),
      293:('ratings',BondWindow,{'bondCode','ratingDate','publishDate','agencyName','rating'}),
      296:('daily',ConvertibleWindow,{'cbCode','tradeDate','preClose','openPrice','highPrice','lowPrice','closePrice','pctChange','amount','conversionValue','conversionPremiumRate'}),
      297:('valuation',ConvertibleWindow,{'cbCode','tradeDate','conversionValue','conversionPremiumRate','pureBondValue','pureBondPremiumRate'})}
OPERATIONS=[]
for entry in reference_catalog()['operations']:
    if entry['number'] not in SPEC:continue
    kind,request,fields=SPEC[entry['number']];properties=entry['responseSchema']['properties']['data']['items']['properties']
    row=compile_model('ConvertibleRow'+str(entry['number']),{'type':'object','properties':{k:v for k,v in properties.items() if k in fields}},response=True)
    OPERATIONS.append(dict(id=entry['operationId'],name=entry['title'],path=entry['path'],method=entry['method'],upstream='findata',source_path='/cb-mirror/'+kind,
        mapper='convertible_'+kind,request=request,row=row,coverage='partial',
        description='本期支持已按证券和完整窗口归档的沪深可转债子集。基本信息发行规模元→百万元；行情金额万元→元，成交量原文单位冲突暂不输出。票息按本期起息日筛选，评级按评级日筛选。未缓存窗口返回50301，不调用上游临时补写。'))


def example_for(op):
    if not op.mapper.startswith('convertible_'):return None
    prefix='bond' if op.mapper in {'convertible_coupons','convertible_ratings'} else 'cb'
    values={prefix+'Code':'110059'}
    if op.mapper in {'convertible_daily','convertible_valuation'}:values.update(beginDate='2025-01-02',endDate='2025-01-03')
    return values


def source_params(op,request):
    if not op.mapper.startswith('convertible_'):return None
    codes=getattr(request,'cbCodes',None) or getattr(request,'bondCodes',None) or [getattr(request,'cbCode',None) or getattr(request,'bondCode',None)]
    result=dict(codes=','.join(codes),page=request.pageNum,page_size=request.pageSize)
    for public,private in (('beginDate','start_date'),('endDate','end_date')):
        value=getattr(request,public,None)
        if value:result[private]=value.isoformat()
    return result


def map_response(op,request,body):
    if not op.mapper.startswith('convertible_'):return None
    try:
        if body['source']!='tushare_cb_mirror_v1' or body['kind']!=op.mapper.removeprefix('convertible_'):raise ValueError('source identity')
        total=body['total'];page=request.pageNum;size=request.pageSize
        if type(total) is not int or total<0 or body['page']!=page or body['page_size']!=size or len(body['items'])!=min(size,max(0,total-(page-1)*size)):raise ValueError('pagination')
        codes=(getattr(request,'cbCodes',None) or getattr(request,'bondCodes',None) or [getattr(request,'cbCode',None) or getattr(request,'bondCode',None)])
        from .contracts import distinct_market_qualified_codes
        if not distinct_market_qualified_codes(codes):raise ValueError('duplicate convertible codes')
        selected={code.split('.')[0] for code in codes}
        suffixed_exch={code.split('.')[0]:{'S' if c.endswith('.SH') else 'Z' for c in codes if '.' in c and c.split('.')[0]==code.split('.')[0]} for code in codes if '.' in code}
        rows=[]
        for raw in body['items']:
            c_val=raw.get('cbCode') or raw.get('bondCode')
            if c_val not in selected:raise ValueError('security mismatch')
            if c_val in suffixed_exch and raw.get('exchange') and raw['exchange'] not in suffixed_exch[c_val]:
                raise ValueError('security exchange mismatch')
            observed=raw.get('tradeDate',raw.get('periodStartDate',raw.get('ratingDate')))
            if observed:
                observed=date.fromisoformat(observed)
                if getattr(request,'beginDate',None) and observed<request.beginDate:raise ValueError('date outside query')
                if getattr(request,'endDate',None) and observed>request.endDate:raise ValueError('date outside query')
            rows.append(op.row.model_validate(raw).model_dump(mode='json',exclude_none=True))
        return dict(code=0,message='ok',data=rows,pageNum=page,pageSize=size,totalCount=total)
    except (ValueError,KeyError,TypeError) as exc:raise APIError(503,50302,'债券数据校验未通过') from exc


def project(mapper,row):return None
