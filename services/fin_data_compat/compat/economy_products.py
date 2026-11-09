"""Bounded, unit-verified local rate/curve and FRED field subsets."""
from datetime import date
import json
from pydantic import Field
from .catalog_source import reference_catalog
from .contracts import PageRequest
from .reference_models import compile_model
from .errors import APIError


class EconomyRequest(PageRequest):
    beginDate:date=date(2020,1,1)
    endDate:date|None=None


class IndicatorRequest(EconomyRequest):
    indicatorCodes:list[str]=Field(default_factory=list,max_length=20)


class CurveRequest(EconomyRequest):
    curveCode:str=Field(pattern='^(CNYYC|USDYC)$')


# Codes are the route's own allowed set. PMI's first code is the one the
# canonical adapter test already requests.
INDICATORS={
    'economy_shibor':tuple(str(601280001+i) for i in range(8)),
    'economy_fred':('150011060','150011061','150011062'),
    'economy_pmi':('110166523','110166522','110166521','110166520','110166519','110166518','110166517','110166516','110253920','110166515','110166514','110166513','110166512','110251896'),
    'economy_cdb':tuple(str(600070001+i) for i in range(18)),
    'economy_credit-note':tuple(str(600120401+i) for i in range(13)),
}
SPEC={188:('government',EconomyRequest,{'date','bnd3m','bnd6m','bnd2y','bnd10y','bnd30y'}),
      189:('money',EconomyRequest,{'date','m0','m1','m2','m0YoyPct','m1YoyPct','m2YoyPct','m0QoqPct','m1QoqPct','m2QoqPct'}),
      202:('shibor',IndicatorRequest,{'indicatorCode','indicatorName','endDate','dataValue'}),
      203:('credit-note',IndicatorRequest,{'indicatorCode','indicatorName','endDate','dataValue'}),
      204:('cdb',IndicatorRequest,{'indicatorCode','indicatorName','endDate','dataValue'}),
      206:('pmi',IndicatorRequest,{'indicatorCode','indicatorName','endDate','dataValue'}),
      207:('cpi',EconomyRequest,{'date','currentMonthData','yoy','mom'}),
      208:('ppi',EconomyRequest,{'date','yoy','mom','accuYoy'}),
      217:('fred',IndicatorRequest,{'indicatorCode','indicatorName','endDate','dataValue'}),
      294:('yield-curve',CurveRequest,{'tradeDate','curveCode','curveName','yield1m','yield3m','yield6m','yield1y','yield2y','yield3y','yield5y','yield7y','yield10y','yield20y','yield30y','tipsYield10y'})}
OPERATIONS=[]
for entry in reference_catalog()['operations']:
    if entry['number'] not in SPEC:continue
    kind,request,fields=SPEC[entry['number']]
    raw=entry['responseSchema']['properties']['data']['items']
    row=compile_model('EconomyRow'+str(entry['number']),{'type':'object','properties':{k:v for k,v in raw['properties'].items() if k in fields}},response=True)
    OPERATIONS.append(dict(id=entry['operationId'],name=entry['title'],path=entry['path'],method=entry['method'],
        upstream='findata',source_path='/economy/'+kind,mapper='economy_'+kind,request=request,row=row,
        description='只读本地已采集宏观和到期收益率。货币供应支持M0/M1/M2亿元及同比/环比，旧缓存仅支持已核验同比；PMI支持已核验的14个制造业分项；CPI为全国当月/同比/环比，PPI为同比/环比/累计同比；FRED仅150011060/61/62。中美债曲线及AA+票据/国开债仅返回实际已有期限，百分数保持百分数。月度镜像须先离线采集，观察期不冒充公布日，未覆盖返回50301。'))


def source_params(op,request):
    if not op.mapper.startswith('economy_'):return None
    if request.endDate and request.beginDate>request.endDate:raise APIError(400,40001,'起始日期不能晚于结束日期')
    codes=getattr(request,'indicatorCodes',[])
    if len(codes)!=len(set(codes)):raise APIError(400,40001,'指标代码不可重复')
    allowed=set(INDICATORS.get(op.mapper,()))
    if codes and not set(codes)<=allowed:raise APIError(400,40001,'该指标尚未开放')
    values=dict(start_date=request.beginDate.isoformat(),page=request.pageNum,page_size=request.pageSize)
    if request.endDate:values['end_date']=request.endDate.isoformat()
    if codes:values['codes']=','.join(codes)
    if hasattr(request,'curveCode'):values['curve_code']=request.curveCode
    return values


def map_response(op,request,body):
    if not op.mapper.startswith('economy_'):return None
    try:
        if body['source']!='local_economy_v1' or body['kind']!=op.mapper.removeprefix('economy_'):raise ValueError('source identity')
        total=body['total'];page=request.pageNum;size=request.pageSize
        if type(total) is not int or total<0 or body['page']!=page or body['page_size']!=size:raise ValueError('pagination')
        if len(body['items'])!=min(size,max(0,total-(page-1)*size)):raise ValueError('incomplete page')
        rows=[op.row.model_validate(row).model_dump(mode='json',exclude_none=True) for row in body['items']]
        for row in rows:
            observed=date.fromisoformat(row.get('date',row.get('tradeDate',row.get('endDate'))))
            if observed<request.beginDate or (request.endDate and observed>request.endDate):raise ValueError('outside window')
            if getattr(request,'indicatorCodes',[]) and str(row.get('indicatorCode')) not in request.indicatorCodes:raise ValueError('indicator mismatch')
        return dict(code=0,message='ok',data=rows,pageNum=page,pageSize=size,totalCount=total)
    except (ValueError,TypeError,KeyError) as exc:raise APIError(503,50302,'宏观数据校验未通过') from exc


def example_for(op):
    if not op.mapper.startswith('economy_'):return None
    # Monthly China prints use the window the canonical PMI test already requests.
    # The curve is a China daily series, so the sample is one A-share trading week.
    example={'pageNum':1,'pageSize':100,'beginDate':'2025-12-01','endDate':'2025-12-31'}
    codes=INDICATORS.get(op.mapper)
    if codes:example['indicatorCodes']=[codes[0]]
    if 'curveCode' in op.request.model_fields:
        example.update(curveCode='CNYYC',beginDate='2026-01-05',endDate='2026-01-09')
    return {key:value for key,value in example.items() if key in op.request.model_fields}


def project(mapper,row):return None
