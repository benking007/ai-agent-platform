"""Actual short-lived flows and latest producer ESG, never guessed historical dates."""
from __future__ import annotations
import json,re,math
from .catalog_source import reference_catalog
from .reference_models import compile_model,models
from .errors import APIError
NUMBERS={31,93};OPERATIONS=[];OVERRIDES={}
NOTES={31:'东方财富ulist实时快照：原始人民币元，主力=超大单+大单；date为真实f124时点的上海日期。离线18股票批量采集，120秒源时点TTL，过期拒绝而不把日线历史冒充实时。',
93:'仅dataSource=1华证官网公开latest总分/等级。总分与分项更新日期不同则不拼接；原评级发布时间未知，publishDate省略，日期筛选暂不支持；不把数据更新日当发布日。dataSource=2需真实MSCI订阅源，未接入50301。'}
for entry in reference_catalog()['operations']:
 if entry['number'] not in NUMBERS:continue
 n=entry['number'];request,response=models(entry);data=entry['responseSchema']['properties']['data'];row=compile_model('StockSignalRow'+str(n),data.get('items',data),response=True)
 OPERATIONS.append(dict(id=entry['operationId'],name=entry['title'],path=entry['path'],method=entry['method'],upstream='findata',source_path='/stock-signals-native/'+str(n),mapper='stock_signals_'+str(n),request=request,row=row,response_model=response,paginated=n==93,coverage='partial',description=NOTES[n]))


def example_for(op):
 if not op.mapper.startswith('stock_signals_'):return None
 return {'stockCode':'600519',**({'dataSource':1} if op.mapper.endswith('_93') else {})}


def source_params(op,request):
 if not op.mapper.startswith('stock_signals_'):return None
 q=request.model_dump(mode='json',exclude_none=True);n=int(op.mapper.rsplit('_',1)[1])
 if (q.get('stockCode') is None)==(q.get('stockCodes') is None):raise APIError(400,40001,'证券单值与列表必须且只能提供一个')
 raw_codes=q.get('stockCodes') or [q['stockCode']]
 if not 1<=len(raw_codes)<=20 or any(not re.fullmatch(r'\d{6}(?:\.(?:SH|SZ|BJ))?',str(code),re.I) for code in raw_codes):raise APIError(400,40001,'需要规范股票代码，列表最多20项')
 from .contracts import distinct_market_qualified_codes
 if not distinct_market_qualified_codes(raw_codes):raise APIError(400,40001,'需要规范股票代码，列表最多20项')
 codes=[str(c).upper() if '.' in str(c) else str(c) for c in raw_codes]
 if 'stockCode' in q:q['stockCode']=codes[0]
 else:q['stockCodes']=codes
 if n==93 and q.get('dataSource')!=1:raise APIError(503,50301,'该评级来源暂不可用')
 if n==93 and (q.get('beginDate') or q.get('endDate')):raise APIError(400,40001,'当前公开评级子集缺少确证发布时间，不支持历史日期筛选')
 return {'query_json':json.dumps(q,ensure_ascii=False,separators=(',',':'))}


def map_response(op,request,body):
 if not op.mapper.startswith('stock_signals_'):return None
 from datetime import date
 n=int(op.mapper.rsplit('_',1)[1]);q=request.model_dump(mode='json',exclude_none=True)
 try:
  if body.get('source')!='native_stock_signals_v1' or body.get('product')!=n or not body.get('methods'):raise ValueError('Unverified producer source')
  raw=body['items'];total=body['total'];page=q.get('pageNum',1);size=q.get('pageSize',100)
  if type(total) is not int or total<0:raise ValueError('Invalid total')
  if n==31 and (total!=1 or len(raw)!=1):raise ValueError('One current stock snapshot required')
  if n==93 and (body.get('page')!=page or body.get('page_size')!=size or len(raw)!=min(size,max(0,total-(page-1)*size))):raise ValueError('Pagination')
  selected={str(v).split('.')[0] for v in (q.get('stockCodes') or [q['stockCode']])};rows=[]
  for item in raw:
   row=op.row.model_validate(item).model_dump(mode='json',exclude_none=True)
   if row.get('stockCode') not in selected:raise ValueError('Wrong stock identity')
   if n==31:
    date.fromisoformat(row['date']);main,large,superlarge=(row[k] for k in ('mainNetInflow','largeNetInflow','superLargeNetInflow'))
    if not math.isclose(main,large+superlarge,abs_tol=1,rel_tol=0.00001):raise ValueError('Flow reconciliation')
   else:
    if row.get('dataSource')!=1 or q.get('dataSource')!=1 or row.get('esgLevel') not in {'AAA','AA','A','BBB','BB','B','CCC','CC','C'} or not 0<=row.get('esgScore',-1)<=100 or 'publishDate' in row:raise ValueError('Actual latest producer grade, score and unknown publication date required')
   rows.append(row)
  out={'code':0,'message':'ok','data':rows[0] if n==31 else rows}
  if n==93:out.update(totalCount=total,pageNum=page,pageSize=size)
  return op.response.model_validate(out).model_dump(mode='json',exclude_none=True)
 except (ValueError,KeyError,TypeError) as exc:raise APIError(503,50302,'资金流或机构评级事实校验未通过') from exc


def project(mapper,row):return None
