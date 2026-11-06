"""True native CLS identities and original website latest observations."""
from copy import deepcopy
from typing import Literal
import json,math,time
from pydantic import BaseModel,Field,model_validator
from .catalog_source import reference_catalog
from .reference_models import compile_model
from .errors import APIError

class QuoteRequest(BaseModel):
    model_config={'extra':'forbid'}
    conceptType:Literal['cls']='cls'
    conceptCode:str=Field(pattern=r'^(?:CLS|cls)[0-9]{5,6}$')

class QuoteListRequest(BaseModel):
    model_config={'extra':'forbid'}
    conceptCodes:list[str]=Field(min_length=1,max_length=20)
    pageNum:int=Field(default=1,ge=1,le=100000)
    @model_validator(mode='after')
    def verify(self):
        import re
        if any(not re.fullmatch(r'cls[0-9]{5,6}',code,re.I) for code in self.conceptCodes) or len({code.lower() for code in self.conceptCodes})!=len(self.conceptCodes):raise ValueError('Explicit unique native CLS scopes required')
        return self

class ConstituentRequest(QuoteRequest):
    sortColumn:Literal['changeRatio','currentPrice','stockCode']='changeRatio'
    order:Literal['asc','desc']='desc'
    page:int=Field(default=1,ge=1,le=100000)
    pageSize:int=Field(default=20,ge=1,le=500)

FIELDS=set('conceptCode conceptName changeRatio changeRatio1W conceptAmount limitUpAmount stockUpAmount stockDownAmount stockBxAmount leadUpStockCode leadUpStockName'.split())
OPERATIONS=[];OVERRIDES={}
for entry in reference_catalog()['operations']:
    n=entry['number']
    if n not in {124,127,130}:continue
    schema=deepcopy(entry['responseSchema']);item=schema['properties']['data'] if n==124 else schema['properties']['data']['items']
    item['properties']={key:value for key,value in item['properties'].items() if key in FIELDS|({'stockRealQuotes'} if n==130 else set())}
    if n==130:
        nested=item['properties']['stockRealQuotes']['items'];nested['properties']={key:value for key,value in nested['properties'].items() if key in {'stockCode','stockName','marketType','currentPrice','changeRatio'}}
        nested['properties']['marketType']['enum']=['sh','sz','bj']
    OPERATIONS.append(dict(id=entry['operationId'],name=entry['title'],path=entry['path'],method=entry['method'],upstream='findata',source_path='/cls-market/'+str(n),mapper='native_cls_'+str(n),request={124:QuoteRequest,127:QuoteListRequest,130:ConstituentRequest}[n],
        row=compile_model('NativeCLSRow'+str(n),item,response=True),response_model=compile_model('NativeCLSResponse'+str(n),schema,response=True),paginated=False,coverage='partial',
        description='财联社官网原生CLS板块代码和原名，非THS/聚源代码映射；公开web_quote/plate/info与stocks完整响应，涨跌幅是小数比例，成份总数严格等于上涨/下跌/平盘总分母，真实治理成份身份逐条核验。仅官网最近一次完整页面观察，有效5分钟；源未给交易所行情时钟，因此不把抓取时间冒充dataTime。未证实总市值/全市场排名/一周领涨ETF等字段不填。127仅支持明确1..20个CLS代码，不声称空数组全市场。130分页作用于stockRealQuotes内部成份列表，totalCount为其完整成份数；只支持实际股价/涨幅/代码排序。'))


def source_params(op,request):
    if not op.mapper.startswith('native_cls_'):return None
    return {'query_json':json.dumps(request.model_dump(mode='json',exclude_none=True),ensure_ascii=False,separators=(',',':'))}


def map_response(op,request,body):
    if not op.mapper.startswith('native_cls_'):return None
    n=int(op.mapper.rsplit('_',1)[1])
    try:
        if body.get('source')!='native_cls_quote' or type(body.get('product')) is not int or body['product']!=n or body.get('methodology')!='cls-public-complete-response-observation-v1':raise ValueError('CLS origin mismatch')
        requested=request.conceptCodes if n==127 else [request.conceptCode];selected={code.upper() for code in requested};raw=body['items'];total=body['total']
        evidence=body.get('evidence')
        if not isinstance(evidence,list) or len(evidence)!=len(requested) or {row.get('conceptCode') for row in evidence}!=selected:raise ValueError('Full CLS source evidence scope required')
        for proof in evidence:
            observed,expiry=proof.get('observed_at'),proof.get('valid_until')
            if type(observed) not in {float,int} or type(expiry) not in {float,int} or not math.isfinite(observed) or not math.isfinite(expiry) or expiry!=observed+300 or observed>time.time()+5 or expiry<time.time():raise ValueError('CLS source observation expired/invalid')
        if not isinstance(raw,list) or type(total) is not int or total<0 or len({row.get('conceptCode') for row in raw})!=len(raw):raise ValueError('CLS page invalid')
        for row in raw:
            if row.get('conceptCode') not in selected or type(row.get('conceptAmount')) is not int or row['conceptAmount']<0 or any(type(row.get(k)) is not int or row[k]<0 for k in ['stockUpAmount','stockDownAmount','stockBxAmount']) or sum(row[k] for k in ['stockUpAmount','stockDownAmount','stockBxAmount'])!=row['conceptAmount']:raise ValueError('CLS identity/population invalid')
        if n==124:
            if len(raw)!=1 or total!=1:raise ValueError('Single concept response required')
            return dict(code=0,message='ok',data=op.row.model_validate(raw[0]).model_dump(mode='json',exclude_none=True))
        if n==127:
            if total!=len(selected) or body.get('page')!=request.pageNum or len(raw)!=min(100,max(0,total-(request.pageNum-1)*100)):raise ValueError('CLS explicit concept scope incomplete')
            return dict(code=0,message='ok',data=[op.row.model_validate(row).model_dump(mode='json',exclude_none=True) for row in raw])
        if len(raw)!=1 or raw[0]['conceptAmount']!=total or body.get('page')!=request.page or body.get('page_size')!=request.pageSize:raise ValueError('CLS constituent total differs')
        stocks=raw[0].get('stockRealQuotes')
        if not isinstance(stocks,list) or len(stocks)!=min(request.pageSize,max(0,total-(request.page-1)*request.pageSize)):raise ValueError('CLS constituent page incomplete')
        row=op.row.model_validate(raw[0]).model_dump(mode='json',exclude_none=True);pages=(total+request.pageSize-1)//request.pageSize;more=request.page<pages
        return dict(code=0,message='ok',data=[row],totalCount=total,pages=pages,page=request.page,pageSize=request.pageSize,hasNextPage=more,nextPage=request.page+1 if more else request.page,lastPage=not more)
    except (ValueError,TypeError,KeyError,AttributeError) as exc:raise APIError(503,50302,'CLS来源或完整成份未通过核验') from exc


def example_for(op):
    if not op.mapper.startswith('native_cls_'):return None
    n=int(op.mapper.rsplit('_',1)[1])
    if n==127:return {'conceptCodes':['CLS80006'],'pageNum':1}
    value={'conceptType':'cls','conceptCode':'CLS80006'}
    if n==130:value.update(sortColumn='changeRatio',order='desc',page=1,pageSize=20)
    return value
