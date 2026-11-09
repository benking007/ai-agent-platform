"""Original publisher ratings and independent transparent research methods."""
from __future__ import annotations
from copy import deepcopy
from datetime import date,datetime
import json
from .catalog_source import reference_catalog
from .reference_models import compile_model,models
from .errors import APIError
NUMBERS={161,164,165,166,167}
REFERENCE={entry['number']:entry for entry in reference_catalog()['operations'] if entry['number'] in NUMBERS}
OPERATIONS=[];OVERRIDES={}
ERRATA={167:{'investRatingChg':[1,2,3,4]}}
NOTES={161:'治理证券的原新闻标题/摘要精确名称或独立代码命中关联度5；不猜行业概念或供应商情绪。',164:'原报告评级措辞的独立规则语气分类publisher-rating-tone-v1；不是全文模型舆情或投资收益预测。',165:'真实离线PDF中文n-gram TF稀疏向量余弦检索，SQL倒排索引top20，非外部供应商embedding等价。',166:'原机构评级sRatingName优先，EM标准化评级不冒充原文；机构代码为EM命名空间。只有原PDF预测表列头与元数据数值交叉核实后定位T=首个预测年-1，EPS元/股与PE倍原值；响应currentYear不能代替逐报告年度证据。date为原报告发布日，非推测完成时间。',167:'同证券同机构真实前后报告的原文评级语气顺序比较；相同=3，上调=1，下调=2，首次未证不填。参考枚举误只列1，按同段描述修为1/2/3/4；不拿EPS变动冒充净利润变动。'}
for n,e in REFERENCE.items():
 schema=deepcopy(e['responseSchema']);raw=schema['properties']['data']['items']
 if n==167:
  for k,v in raw['properties'].items():
   if k.endswith('Chg'):v['enum']=[1,2,3,4]
 if n==166:
  raw['properties']['date']['description']='原报告公开发布日期；完成时点未提供，不作推测'
  raw['properties']['institutionCode']['description']='东方财富研报机构代码，明确来源命名空间'
 request,_=models(e);row=compile_model('ResearchNativeRow'+str(n),raw,response=True);response=compile_model('ResearchNativeResponse'+str(n),schema,response=True)
 OPERATIONS.append(dict(id=e['operationId'],name=e['title'],path=e['path'],method=e['method'],upstream='findata',source_path='/research-products/'+str(n),mapper='research_'+str(n),request=request,row=row,response_model=response,paginated='totalCount' in schema['properties'],coverage='partial',description=NOTES[n]+' 离线完整分页快照/修订和TTL，未采集窗口50301。'))

def example_for(op):
 if not op.mapper.startswith('research_'):return None
 return {'query':'贵州茅台盈利预测'} if op.mapper=='research_165' else {'stockCode':'600519'}

def source_params(op,request):
 if not op.mapper.startswith('research_'):return None
 n=int(op.mapper.split('_')[1]);q=request.model_dump(mode='json',exclude_none=True)
 if n!=165 and not q.get('stockCode'):raise APIError(400,40001,'本原生子集需要stockCode')
 if q.get('industryCode') or q.get('conceptCode'):raise APIError(400,40001,'行业概念关联未核验')
 if n==161 and any(q.get(k) is not None for k in ('newsType','newsLevel','sentiment')):raise APIError(400,40001,'此原生子集尚无所选新闻分类')
 if q.get('categoryCode') not in (None,'000200'):raise APIError(400,40001,'仅已核验公司研究类别')
 if n==164:
  for key in ('beginTime','endTime'):
   value=q.get(key)
   if value and len(value)>10 and value[11:] not in ('00:00:00','23:59:59'):raise APIError(400,40001,'研报来源仅有发布日期，不支持日内时间截断')
 if n==164 and q.get('minRelevance') is not None:raise APIError(400,40001,'未采用供应商相关度量表')
 return {'query_json':json.dumps(q,ensure_ascii=False,separators=(',',':'))}

def map_response(op,request,body):
 if not op.mapper.startswith('research_'):return None
 n=int(op.mapper.split('_')[1]);q=request.model_dump(mode='json',exclude_none=True)
 try:
  if body.get('source')!='native_research_v1' or body.get('product')!=n or not body.get('methods'):raise ValueError('Research identity')
  page=q.get('pageNum',1);size=q.get('pageSize',100);total=body['total'];items=body['items']
  if type(total) is not int or total<0 or type(body.get('page')) is not int or type(body.get('page_size')) is not int or body.get('page')!=page or body.get('page_size')!=size or len(items)!=min(size,max(0,total-(page-1)*size)):raise ValueError('Research pagination')
  if n!=165:
   master=body['security'];stock=q['stockCode']
   if not isinstance(master,dict) or not isinstance(master.get('symbol'),str) or master.get('code')!=stock.split('.')[0] or master['symbol'].split('.')[0]!=master['code'] or ('.' in stock and master['symbol']!=stock):raise ValueError('Research stock identity')
  rows=[]
  for item in items:
   if n!=165 and item.get('stockSymbol') and item['stockSymbol']!=body['security']['symbol']:raise ValueError('Research row symbol mismatch')
   row=op.row.model_validate(item).model_dump(mode='json',exclude_none=True)
   code=row.get('entityCode') if n==161 else row.get('stockCode')
   if n!=165 and code!=body['security']['code']:raise ValueError('Research row identity')
   if n==164 and (row.get('sentiment') is None or not row.get('keyReason')):raise ValueError('Missing original rating tone')
   if n==166 and not row.get('ratingDescription') and not any(row.get('epsForecastT'+str(i)) is not None for i in [1,2,3]):raise ValueError('Missing actual forecast/rating')
   if n==167 and row.get('investRatingChg') not in [1,2,3]:raise ValueError('Unverified actual rating change')
   if n==165 and not row.get('chunk'):raise ValueError('Missing real PDF chunk')
   if n==161 and not row.get('title'):raise ValueError('Missing real news')
   if q.get('guid') and row.get('guid')!=q['guid']:raise ValueError('Report guid mismatch')
   if q.get('sentiment') is not None and row.get('sentiment')!=q['sentiment']:raise ValueError('Sentiment filter mismatch')
   when=row.get('date',row.get('pubDate'))
   if n!=167 and not when:raise ValueError('Missing publication date')
   if n in (164,166) and not row.get('guid'):raise ValueError('Missing report identity')
   if when:
    datetime.fromisoformat(when)
    start=q.get('beginDate',q.get('beginTime'));end=q.get('endDate',q.get('endTime'))
    if start and when[:10]<start[:10]:raise ValueError('Before research window')
    if end and when[:10]>end[:10]:raise ValueError('After research window')
   rows.append(row)
  result={'code':0,'message':'ok','data':rows}
  if op.paginated:result.update(pageNum=page,pageSize=size,totalCount=total)
  return op.response.model_validate(result).model_dump(mode='json',exclude_none=True)
 except (ValueError,KeyError,TypeError) as exc:raise APIError(503,50302,'研报或实体新闻校验未通过') from exc

def project(mapper,row):return None
