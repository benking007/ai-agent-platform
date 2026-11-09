"""Source-proven HK corporate histories and mainland margin securities; offline only."""
from __future__ import annotations
from copy import deepcopy
from datetime import date,datetime
from decimal import Decimal,InvalidOperation
import csv,hashlib,io,json,re
from lxml import html
from . import supplementary_cache as cache
from .contracts import compile_model,request_schema
NUMBERS={103,104,174,175,185}
PROFILES={}
for n in NUMBERS:
 e=cache.reviewed.ENTRIES['api-'+str(n)]
 PROFILES[n]={'request':compile_model('HKMarginRequest'+str(n),request_schema(e)),
 'row':compile_model('HKMarginRow'+str(n),deepcopy(e['responseSchema']['properties']['data']['items']),response=True),
 'measures':{103:('conversionRatePct',),104:('targetType',),174:('stockNameEn','stockName'),175:('mainBoardListDate',),185:('commonStockNum','totalNum')}[n],
 'scope':('stock','stockCode','stockCodes')}
 if n in {103,174,175,185}:PROFILES[n]['date']={103:'publishDate',174:'effectiveDate',175:'mainBoardListDate',185:'changeDate'}[n]
cache.register(PROFILES)
METHOD='hk-margin-primary-facts-v1'


def document(raw):
 text=raw.decode('utf-8-sig') if isinstance(raw,bytes) else raw
 if '\ufffd' in text:raise ValueError('Corrupt public encoding')
 return html.fromstring(text)


def observed_date(raw):
 value=str(raw).strip()
 return datetime.strptime(value,'%d/%m/%Y').date().isoformat() if '/' in value else date.fromisoformat(value[:10]).isoformat()


def number(raw,scale=1):
 text=str(raw).strip().replace(',','')
 if text in {'--','—','-',''}:return None
 try:value=Decimal(text)*scale
 except InvalidOperation as exc:raise ValueError('Unparsed original financial unit') from exc
 if not value.is_finite() or value<0:raise ValueError('Invalid financial quantity')
 return int(value) if value==value.to_integral_value() else float(value)


def masters(conn,market=None):
 where="instrument_type='equity' AND is_index=0 AND governance_flag<>'quarantine'"
 if market:where+=" AND market='"+market+"'"
 else:where+=" AND market IN ('SH','SZ','BJ') AND currency='CNY'"
 rows=cache._rows(conn,'SELECT symbol,code,name,market FROM core_instruments WHERE '+where)
 return {row['symbol']:row for row in rows}


def margin_notice(raw,authority):
 tree=document(raw);text=' '.join(tree.text_content().split())
 if '民生证券' not in text or '可充抵保证金证券、折算率变动' not in text:raise ValueError('Not a broker conversion-rate notice')
 match=re.search(r'信息来源：?\s*公告公示\s*(\d{4}-\d{2}-\d{2})',text)
 if not match:raise ValueError('Actual broker publication date missing')
 day=observed_date(match[1]);records=[]
 for table in tree.xpath('//table'):
  rows=table.xpath('.//tr')
  if not rows:continue
  headers=[''.join(x.text_content().split()) for x in rows[0].xpath('./td|./th')]
  if '调整后公司折算率(%)' not in headers:continue
  index=headers.index('调整后公司折算率(%)')
  for tr in rows[1:]:
   cells=[''.join(x.text_content().split()) for x in tr.xpath('./td|./th')]
   if len(cells)!=len(headers):raise ValueError('Broker notice table layout')
   symbol=cells[0].upper();master=authority.get(symbol)
   if master is None:continue # fund/bond identities must not be exposed as stock
   rate=number(cells[index])
   if rate is None:continue # withdrawn collateral is not a fake zero ratio
   if rate>100:raise ValueError('Broker percent is not a fraction or margin requirement')
   records.append({'key':symbol+':'+day+':minsheng','data':{'stockCode':master['code'],'stockName':cells[1],
    'publishDate':day,'publisher':'民生证券股份有限公司','conversionRatePct':rate}})
 return day,records


def margin_notice_docx(docx_bytes,page_bytes,authority):
 import zipfile,xml.etree.ElementTree as ET
 page_text=page_bytes.decode('utf-8','ignore') if isinstance(page_bytes,bytes) else str(page_bytes)
 match=re.search(r'(\d{4}-\d{2}-\d{2})\s+\d{2}:\d{2}:\d{2}',page_text) or re.search(r'(\d{4}-\d{2}-\d{2})',page_text)
 if not match:raise ValueError('Actual broker publication date missing')
 day=observed_date(match[1]);records=[]
 with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
  root=ET.fromstring(zf.read('word/document.xml'))
 ns={'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
 for tbl in root.findall('.//w:tbl',ns):
  rows=[]
  for tr in tbl.findall('.//w:tr',ns):
   rows.append([''.join((t.text or '') for t in tc.findall('.//w:t',ns)).strip() for tc in tr.findall('./w:tc',ns)])
  if not rows or '调整后公司折算率(%)' not in rows[0]:continue
  headers=rows[0];index=headers.index('调整后公司折算率(%)')
  for cells in rows[1:]:
   if len(cells)!=len(headers):continue
   symbol=cells[0].upper();master=authority.get(symbol)
   if master is None and re.fullmatch(r'\d{6}\.(?:SH|SZ|BJ)',symbol):
    master={'code':symbol.split('.')[0],'symbol':symbol,'name':cells[1]}
   if master is None:continue
   rate=number(cells[index])
   if rate is None or rate>100:continue
   records.append({'key':symbol+':'+day+':minsheng','data':{'stockCode':master['code'],'stockName':cells[1],
    'publishDate':day,'publisher':'民生证券股份有限公司','conversionRatePct':rate}})
 return day,records


def sse_targets(raw,target_type,authority):
 text=raw.decode('utf-8');title={1:'融资买入标的证券一览表',2:'融券卖出标的证券一览表',3:'融资融券可充抵保证金证券一览表'}[target_type]
 if title not in text:raise ValueError('Official list business role mismatch')
 dates=re.findall(r'(?:showdate\s*=\s*\x27(\d{8})|staticDate:\s*"(\d{4}-\d{2}-\d{2}))',text)
 values={observed_date(a or b) for a,b in dates}
 if len(values)!=1:raise ValueError('Official list actual as-of date missing/ambiguous')
 day=values.pop();records=[];seen=set()
 # Parse only fixed static data triples. Never execute JavaScript.
 for seq,code,name in re.findall(r"\[\s*'([0-9]+)'\s*,\s*'([0-9]{6})\s*'\s*,\s*'([^']+)'\s*\]",text):
  if code in seen:raise ValueError('Duplicate official collateral list record')
  seen.add(code);master=authority.get(code+'.SH')
  if master is None:continue
  records.append({'key':code+':'+str(target_type),'data':{'stockCode':code,'stockName':name.strip(),'targetType':str(target_type)}})
 if len(seen)<100 or not records:raise ValueError('Incomplete/unparsed official list')
 return day,records


def hk_share_changes(raw,master):
 tree=document(raw);title=''.join(tree.xpath('//title/text()'))
 if not re.search(r'\(HK0*'+str(int(master['code']))+r'\)',title):raise ValueError('HK issuer identity missing')
 tables=[]
 for table in tree.xpath('//table'):
  headers=[''.join(x.text_content().split()) for x in table.xpath('./thead/tr/th')]
  if headers==['公告日期','普通股(百万股)','变动原因','变动日期']:tables.append(table)
 if len(tables)!=1:raise ValueError('Actual ordinary-share history/unit unavailable')
 records=[];seen=set()
 for tr in tables[0].xpath('./tbody/tr'):
  cells=[''.join(x.text_content().split()) for x in tr.xpath('./td')]
  if len(cells)!=4:raise ValueError('HK capital history layout changed')
  pub,changed=observed_date(cells[0]),observed_date(cells[3]);shares=number(cells[1],1000000)
  if shares is None or (pub,changed) in seen:raise ValueError('HK actual capital-change facts invalid')
  seen.add((pub,changed));records.append({'key':pub+':'+changed,'data':{'stockCode':master['code'],'stockName':master['name'],
    'pubDate':pub,'changeDate':changed,'commonStockNum':shares}})
 if not records:raise ValueError('No actual ordinary-share changes')
 return records


def short_directory(raw):
 tree=document(raw);out=[]
 for tr in tree.xpath('//tr'):
  cells=tr.xpath('./td');links=[x for x in tr.xpath('.//a/@href') if x.endswith('.csv')]
  if len(cells)<4 or not links:continue
  effective,update=(' '.join(cells[i].text_content().split()) for i in (0,1))
  if not re.fullmatch(r'\d{2}/\d{2}/\d{4}',effective) or not re.fullmatch(r'\d{2}/\d{2}/\d{4}',update):continue
  out.append({'effective':observed_date(effective),'update':observed_date(update),'remark':' '.join(cells[-1].text_content().split()),'path':links[0]})
 if not out or any(out[i]['effective']<out[i+1]['effective'] for i in range(len(out)-1)):raise ValueError('HK official chronology not verified')
 return out


def designated(raw,expected_date):
 text=raw.decode('utf-8-sig');lines=text.splitlines()
 if 'List of Designated Securities Eligible for Short Selling' not in text:raise ValueError('Wrong HK list')
 match=re.search(r'Effective date\s*:\s*(\d{2}/\d{2}/\d{4})',text)
 if match is None or observed_date(match[1])!=expected_date:raise ValueError('HK effective date mismatch')
 start=next((i for i,line in enumerate(lines) if line.startswith('No.,Stock Code,Stock Short Name,')),None)
 if start is None:raise ValueError('HK official CSV schema')
 result={}
 for row in csv.DictReader(lines[start:]):
  if row.get('Type')!='EQTY' or row.get('Currency')!='HKD':continue
  code=row.get('Stock Code','')
  if not code.isdigit() or len(code)>5:raise ValueError('HK exact code grammar')
  code=code.zfill(5)
  if code in result:raise ValueError('Duplicate HK equity code')
  result[code]=row
 if len(result)<100:raise ValueError('Incomplete HK CSV')
 return result


def name_changes(after_raw,before_raw,event,previous,authority):
 after=designated(after_raw,event['effective']);before=designated(before_raw,previous['effective']);out=[]
 for code,row in after.items():
  if code not in before or 'Name' not in row.get('Remarks','') or code+'.HK' not in authority:continue
  old=before[code]['Stock Short Name'];new=row['Stock Short Name']
  if old==new:continue # Chinese-only change cannot be inferred from English CSV
  out.append({'key':code+':'+event['effective'],'data':{'stockCode':code,'stockNameEnPrev':old,'stockNameEn':new,
      'effectiveDate':event['effective']}})
 return out


def listing_transfers(raw,year,authority):
 import openpyxl
 book=openpyxl.load_workbook(io.BytesIO(raw),read_only=True,data_only=True);result=[];seen=set()
 try:
  for sheet in book:
   headers=None
   for row in sheet.iter_rows(values_only=True):
    text=[str(v or '').strip() for v in row]
    if 'Stock Code' in text and any('Date of Listing' in v for v in text):headers=text;continue
    if headers is None or not any('Transfer of Listing from GEM to Main Board' in v for v in text):continue
    code=text[headers.index('Stock Code')]
    if not re.fullmatch(r'\d{5}',code):continue # worksheet continuation rows, not extra transfers
    i=next(i for i,v in enumerate(headers) if 'Date of Listing' in v);value=row[i]
    if not isinstance(value,datetime) or value.year!=year:raise ValueError('Actual main-board listing date missing')
    if code+'.HK' not in authority:continue
    if code in seen:raise ValueError('Duplicate transfer record')
    seen.add(code);result.append({'key':code+':'+value.date().isoformat(),'data':{'stockCode':code,'mainBoardListDate':value.date().isoformat()}})
 finally:book.close()
 if not result:raise ValueError('No verified transfers in supported annual workbook')
 return result


def publish(conn,n,records,source,evidence,*,ttl=86400,as_of=None):
 if n==104 and as_of is None:raise ValueError('Actual target-list as-of date required')
 observed=observed_date(as_of) if as_of else None
 grouped={}
 for row in records:grouped.setdefault(row['data']['stockCode'],[]).append(row)
 proofs=[]
 try:
  for code,rows in grouped.items():
   field=PROFILES[n].get('date');days=[row['data'][field] for row in rows] if field else [observed]
   proofs.append(cache.publish(conn,n,rows,scope_kind='stock',scope_key=code,start=min(days),end=max(days),source=source,
      method=METHOD,evidence=evidence,units={'share_counts':'shares','conversionRatePct':'percent','history':'observed exact records, not exhaustive vendor history'},ttl=ttl,commit=False))
  if not proofs:raise ValueError('No verified source facts')
  conn.commit()
 except BaseException:conn.rollback();raise
 return {'quality':{'status':'ready','complete':True,'row_count':len(records),'coverage_start':min(p['window_start'] for p in proofs) if 'window_start' in proofs[0] else min([row['data'][PROFILES[n]['date']] for row in records]) if PROFILES[n].get('date') else observed,
 'coverage_end':max([row['data'][PROFILES[n]['date']] for row in records]) if PROFILES[n].get('date') else observed,
 'source':source,'method_version':METHOD,'observed_at':min(p['observed_at'] for p in proofs),'valid_until':min(p['valid_until'] for p in proofs)}}
