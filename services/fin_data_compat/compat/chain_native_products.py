"""Evidence-backed own product namespace, and official LME closing inventories."""
from __future__ import annotations
from copy import deepcopy
import json
from .catalog_source import reference_catalog
from .reference_models import compile_model,models
from .errors import APIError
NUMBERS={278,279,280,289}
REFERENCE={e['number']:e for e in reference_catalog()['operations'] if e['number'] in NUMBERS}
OPERATIONS=[];OVERRIDES={}
NOTES={278:'独立invstbot:product命名空间；发行人原文披露的产品/材料/渠道节点，扁平level=1，不冒充供应商产业分类或SW行业。productCode为本节点，parentCode只在原文父节点关系被证实时才提供。',279:'仅发行人PDF明确披露的生产原料/销售渠道直接关系；主体P、材料M、渠道D与上下游按原文，不推断客户供应商，不猜重要性。',280:'治理证券+真实公告发布日期/报告期末+PDF原文位置证据的公司产品直接关联，独立命名空间，不作行业同名关联。',289:'LME官方公开月度工作簿内的实际逐交易日期末总库存，单位公吨。futureCode采用原工作簿AA/AH/CA/CO/NA/NI/PB/SN/ZS列代码，合计所有地点/形态，不冒充某仓库/形态明细。日频观察不冒充实时发布；逐仓进出/有效/注销完整日流需官方许可源，不造字段。'}
for n,e in REFERENCE.items():
 schema=deepcopy(e['responseSchema']);raw=schema['properties']['data']['items']
 if n==278:
  raw['properties']['productCode']['description']='本平台原文产品节点编码（invstbot:product命名空间）'
  raw['properties']['parentCode']['description']='已验证直属父节点；未验证则省略'
 request,_=models(e);row=compile_model('NativeChainRow'+str(n),raw,response=True);response=compile_model('NativeChainResponse'+str(n),schema,response=True)
 OPERATIONS.append(dict(id=e['operationId'],name=e['title'],path=e['path'],method=e['method'],upstream='findata',source_path='/chain-native/'+str(n),mapper='chain_native_'+str(n),request=request,row=row,response_model=response,paginated='totalCount' in schema['properties'],coverage='partial',description=NOTES[n]+' 离线采集与不可变校验，本地缺范围50301。'))

def example_for(op):
 if not op.mapper.startswith('chain_native_'):return None
 n=int(op.mapper.rsplit('_',1)[1]);return {278:{'productName':'茅台酒'},279:{'productName':'茅台酒'},280:{'stockCodes':['600519']},289:{'futureCode':'CA'}}[n]

def source_params(op,request):
 if not op.mapper.startswith('chain_native_'):return None
 n=int(op.mapper.rsplit('_',1)[1]);q=request.model_dump(mode='json',exclude_none=True)
 if n in {278,279} and not(q.get('productCode') or q.get('productName')):raise APIError(400,40001,'本原生子集需要产品名称或独立编码')
 if n==289:
  if (q.get('futureCode') is None)==(q.get('futureCodes') is None):raise APIError(400,40001,'产品单值与列表必须且只能提供一个')
  if not set(q.get('futureCodes') or [q['futureCode']])<={'AA','AH','CA','CO','NA','NI','PB','SN','ZS'}:raise APIError(400,40001,'仅支持官方公开总库存列代码')
 return {'query_json':json.dumps(q,ensure_ascii=False,separators=(',',':'))}

def map_response(op,request,body):
 if not op.mapper.startswith('chain_native_'):return None
 n=int(op.mapper.rsplit('_',1)[1]);q=request.model_dump(mode='json',exclude_none=True)
 try:
  if body.get('source')!=('native_supplementary_v1' if n==289 else 'native_chain_v1') or body.get('product')!=n or not body.get('methods'):raise ValueError('Chain source identity')
  page=q.get('pageNum',1);size=q.get('pageSize',100);total=body['total'];raw=body['items']
  if type(total) is not int or total<0:raise ValueError('Invalid count')
  if op.paginated and (type(body.get('page')) is not int or type(body.get('page_size')) is not int or body.get('page')!=page or body.get('page_size')!=size or len(raw)!=min(size,max(0,total-(page-1)*size))):raise ValueError('Chain pagination')
  if not op.paginated and total!=len(raw):raise ValueError('Unpaginated truncation')
  rows=[]
  for item in raw:
   row=op.row.model_validate(item).model_dump(mode='json',exclude_none=True)
   if n==289:
    if row.get('futureCode') not in (q.get('futureCodes') or [q['futureCode']]) or row.get('inventoryClose') is None:raise ValueError('LME identity/measurement')
   else:
    if not row.get('productCode','').startswith('invstbot:product:') or not row.get('productName'):raise ValueError('Native product namespace')
    for key in ('productCode','productName'):
     if q.get(key) and row.get(key)!=q[key]:raise ValueError('Product selector mismatch')
    if n in {279,280} and not row.get('relatedCode','').startswith('invstbot:product:'):raise ValueError('Missing evidenced relation')
    if n==280 and row.get('stockCode') not in q['stockCodes']:raise ValueError('Issuer identity mismatch')
   if n in (280,289):
    from datetime import date
    field='publishDate' if n==280 else 'tradeDate'
    when=date.fromisoformat(row[field]).isoformat()
    if q.get('beginDate') and when<q['beginDate']:raise ValueError('Before requested date')
    if q.get('endDate') and when>q['endDate']:raise ValueError('After requested date')
    if n==280:date.fromisoformat(row['reportDateEnd'])
   rows.append(row)
  result={'code':0,'message':'ok','data':rows}
  if op.paginated:result.update(pageNum=page,pageSize=size,totalCount=total)
  return op.response.model_validate(result).model_dump(mode='json',exclude_none=True)
 except (ValueError,KeyError,TypeError) as exc:raise APIError(503,50302,'产业链或LME事实校验未通过') from exc

def project(mapper,row):return None
