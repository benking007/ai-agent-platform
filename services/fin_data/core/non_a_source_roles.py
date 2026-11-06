"""Official B-share exclusion proofs; no security-prefix role inference."""
from __future__ import annotations
from datetime import datetime,date
import hashlib,io,json,re,time
import httpx
from open_products.supplementary_cache import _rows


def parse_sse(body):
 rows=body.get('result');meta=body.get('pageHelp',{})
 if not isinstance(rows,list) or not rows or type(meta.get('total')) is not int or meta['total']!=len(rows) or len(rows)>=1000:raise ValueError('Official SSE B-share inventory incomplete')
 out=[]
 for raw in rows:
  code=raw.get('B_STOCK_CODE')
  if raw.get('STOCK_TYPE')!='2' or not isinstance(code,str) or not re.fullmatch(r'\d{6}',code) or not raw.get('SEC_NAME_CN'):raise ValueError('Official SSE B-share role fields differ')
  if datetime.strptime(raw['LIST_DATE'],'%Y%m%d').date()>date.today():raise ValueError('Official B-share future listing')
  out.append({'symbol':code+'.SH','share_class':'B','raw':raw})
 if len({r['symbol'] for r in out})!=len(out):raise ValueError('Official B-share duplicate')
 return out


def parse_szse(blob):
 import openpyxl
 book=openpyxl.load_workbook(io.BytesIO(blob),read_only=True,data_only=True)
 try:
  iterator=book.active.iter_rows(values_only=True);headers=list(next(iterator));column=headers.index('B股代码');name=headers.index('B股简称')
  out=[]
  for values in iterator:
   if not any(value is not None for value in values):continue
   code=values[column]
   if not isinstance(code,str) or not re.fullmatch(r'\d{6}',code) or not values[name]:raise ValueError('Official SZ B-share role fields differ')
   out.append({'symbol':code+'.SZ','share_class':'B','raw':dict(zip(headers,values))})
 finally:book.close()
 if not out or len(out)>=1000 or len({r['symbol'] for r in out})!=len(out):raise ValueError('Official SZ B-share inventory incomplete')
 return out


def fetch(venue,client=None):
 owned=client is None;client=client or httpx.Client(timeout=20,follow_redirects=False)
 try:
  if venue=='SH':
   url='https://query.sse.com.cn/sseQuery/commonQuery.do';params={'type':'inParams','sqlId':'COMMON_SSE_CP_GPJCTPZ_GPLB_GP_L','STOCK_TYPE':'2','REG_PROVINCE':'','CSRC_CODE':'','STOCK_CODE':'','COMPANY_STATUS':'2,4,5,7,8','isPagination':'true','pageHelp.pageSize':1000,'pageHelp.pageNo':1,'pageHelp.beginPage':1,'pageHelp.endPage':1,'pageHelp.cacheSize':1}
   referer='https://www.sse.com.cn/assortment/stock/list/share/'
  elif venue=='SZ':
   url='https://www.szse.cn/api/report/ShowReport';params={'SHOWTYPE':'xlsx','CATALOGID':'1110','TABKEY':'tab2'};referer='https://www.szse.cn/market/product/stock/list/index.html'
  else:raise ValueError('Unsupported official non-A role venue')
  with client.stream('GET',url,params=params,headers={'Referer':referer,'User-Agent':'Mozilla/5.0'}) as response:
   response.raise_for_status();blob=bytearray()
   for part in response.iter_bytes():
    blob.extend(part)
    if len(blob)>8000000:raise ValueError('Official B-share byte budget')
  return parse_sse(json.loads(blob)) if venue=='SH' else parse_szse(bytes(blob))
 finally:
  if owned:client.close()


def proven_non_a(conn,symbol):
 venue=symbol.rsplit('.',1)[-1]
 if venue not in {'SH','SZ'}:return False
 try:rows=_rows(conn,"SELECT * FROM open_base_snapshot WHERE dataset='official_b_share' AND scope_key=%s ORDER BY observed_at DESC,batch_id DESC LIMIT 1",(venue,))
 except Exception as exc:
  if getattr(exc,'args',())[0:1]==(1146,) or 'no such table: open_base_snapshot' in str(exc):return False
  raise
 if rows and rows[0]['valid_until']>time.time():
  header=rows[0]
  if hashlib.sha256(header['payload_json'].encode()).hexdigest()!=header['payload_hash']:raise LookupError('Non-A role inventory corrupted')
  body=json.loads(header['payload_json'])
  if len(body)!=header['row_count'] or any(r.get('share_class')!='B' or not str(r.get('symbol','')).endswith('.'+venue) for r in body):raise LookupError('Non-A role inventory manifest differs')
 else:
  body=fetch(venue)
  from core.open_platform_bootstrap import save_audit
  save_audit(conn,'official_b_share',venue,body,ttl=172800)
 return symbol in {row['symbol'] for row in body}
