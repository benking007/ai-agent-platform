"""Exact reference paths with independently verified HK/margin subsets."""
from __future__ import annotations
import json
from .catalog_source import reference_catalog
from .reference_models import models,compile_model
from .errors import APIError
NUMBERS={103,104,174,175,185};OPERATIONS=[];OVERRIDES={}
NOTES={103:'民生证券公开调整公告的公司折算率，百分数原值；publishDate为真实公告日，日期过滤按公告日，不将日快照或采集时间伪装changeDate/nextChangeDate；不是全券商完整历史。',
104:'上交所每日公开融资买入(1)/融券卖出(2)股票名单；仅确证仍在名单的记录，未披露原始entryDate/exitDate则省略；不将快照日期当纳入日。担保名单原文无独立日期暂不混入。',
174:'HKEX卖空证券历史CSV中明确标记改名的治理港股，提供前后英文交易简称；effectiveDate取正式名单生效日，目录更新日只入来源证据，未知发行人原公告日省略；仅此公开子集，不推测中文简称或全市场完整沿革。',
175:'HKEX年度Main Board New Listing Report明确Transfer of Listing from GEM to Main Board记录的真实主板上市日期；未知原GEM代码/末日/公告日省略，不把prospectus日期挪用为公告日。',
185:'THS港股股本历史中明确普通股(百万股)×1000000为股，保留原表精度而不声称精确到单股，真实公告日/变动日；只提供commonStockNum，不将港股上市股数混作公司全部类别总股本，不编H股或优先股数量。'}
for e in reference_catalog()['operations']:
 if e['number'] not in NUMBERS:continue
 n=e['number'];request,response=models(e);row=compile_model('HKMarginRow'+str(n),e['responseSchema']['properties']['data']['items'],response=True)
 OPERATIONS.append(dict(id=e['operationId'],name=e['title'],path=e['path'],method=e['method'],upstream='findata',source_path='/hk-margin-native/'+str(n),mapper='hk_margin_'+str(n),request=request,row=row,response_model=response,paginated='totalCount' in e['responseSchema']['properties'],coverage='partial',description=NOTES[n]+' 离线不可变校验，未知身份/范围/源过期返回50301。'))


def example_for(op):
 if not op.mapper.startswith('hk_margin_'):return None
 return {'stockCode':{103:'920038.BJ',104:'600519.SH',174:'02490.HK',175:'03774.HK',185:'00700.HK'}[int(op.mapper.rsplit('_',1)[1])]}


def _normalize_selector(n, value):
 import re
 pattern=r'\d{5}(?:\.HK)?' if n>=174 else r'\d{6}(?:\.(?:SH|SZ|BJ))?'
 if not isinstance(value,str) or not re.fullmatch(pattern,value,re.I):
  raise APIError(400,40001,'需要有效规范证券代码，列表最多20项')
 return value.split('.')[0]


def source_params(op,request):
 if not op.mapper.startswith('hk_margin_'):return None
 n=int(op.mapper.rsplit('_',1)[1]);q=request.model_dump(mode='json',exclude_none=True)
 if (q.get('stockCode') is None)==(q.get('stockCodes') is None):raise APIError(400,40001,'证券单值与列表必须且只能提供一个')
 values=[_normalize_selector(n,v) for v in (q.get('stockCodes') or [q['stockCode']])]
 if not 1<=len(values)<=20 or len(values)!=len(set(values)):raise APIError(400,40001,'需要有效规范证券代码，列表最多20项')
 if 'stockCode' in q:q['stockCode']=values[0]
 else:q['stockCodes']=values
 return {'query_json':json.dumps(q,ensure_ascii=False,separators=(',',':'))}


def map_response(op,request,body):
 if not op.mapper.startswith('hk_margin_'):return None
 from datetime import date
 n=int(op.mapper.rsplit('_',1)[1]);q=request.model_dump(mode='json',exclude_none=True)
 try:
  if body.get('source')!='native_hk_margin_v1' or body.get('product')!=n or not body.get('methods'):raise ValueError('Source identity')
  total=body['total'];raw=body['items'];page=q.get('pageNum',1);size=q.get('pageSize',100)
  if type(total) is not int or total<0:raise ValueError('Invalid row count')
  if op.paginated and (body.get('page')!=page or body.get('page_size')!=size or len(raw)!=min(size,max(0,total-(page-1)*size))):raise ValueError('Pagination mismatch')
  if not op.paginated and total!=len(raw):raise ValueError('Unpaginated truncation')
  rows=[];selected={v.split('.')[0] for v in (q.get('stockCodes') or [q['stockCode']])}
  for item in raw:
   row=op.row.model_validate(item).model_dump(mode='json',exclude_none=True)
   if row.get('stockCode') not in selected:raise ValueError('Security selector mismatch')
   measurement={103:'conversionRatePct',104:'targetType',174:'stockNameEn',175:'mainBoardListDate',185:'commonStockNum'}[n]
   if row.get(measurement) is None or isinstance(row[measurement],bool):raise ValueError('No genuine business fact')
   if n==103 and not 0<=row[measurement]<=100:raise ValueError('Percent out of range')
   if n==185 and row[measurement]<0:raise ValueError('Negative shares')
   if n in {103,174,175,185}:
    field={103:'publishDate',174:'effectiveDate',175:'mainBoardListDate',185:'changeDate'}[n];when=date.fromisoformat(row[field]).isoformat()
    if q.get('beginDate') and when<q['beginDate'] or q.get('endDate') and when>q['endDate']:raise ValueError('Outside requested date window')
   rows.append(row)
  out={'code':0,'message':'ok','data':rows}
  if op.paginated:out.update(pageNum=page,pageSize=size,totalCount=total)
  return op.response.model_validate(out).model_dump(mode='json',exclude_none=True)
 except (ValueError,KeyError,TypeError) as exc:raise APIError(503,50302,'港股或融资融券事实校验未通过') from exc


def project(mapper,row):return None
