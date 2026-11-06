"""LME official public daily closing-stock grid; no warehouse detail invention."""
from __future__ import annotations
from datetime import datetime,date
import io,re,hashlib
from . import supplementary_cache as cache
from .contracts import compile_model,request_schema
from .remaining_macro_parsers import number,record
CODES={'AA','AH','CA','CO','NA','NI','PB','SN','ZS'}
ENTRY=cache.reviewed.ENTRIES['api-289']
ROW=compile_model('NativeLmeInventoryRow',ENTRY['responseSchema']['properties']['data']['items'],response=True)
REQUEST=compile_model('NativeLmeInventoryRequest',request_schema(ENTRY))
cache.register({289:dict(row=ROW,request=REQUEST,date='tradeDate',measures=('inventoryClose',),scope=('future','futureCode','futureCodes'),allowed={'futureCode':CODES,'futureCodes':CODES})})


def parse(raw):
 from openpyxl import load_workbook
 workbook=load_workbook(io.BytesIO(raw),data_only=True,read_only=True)
 if workbook.sheetnames!=['Closing Stock']:raise ValueError('Wrong LME public workbook')
 rows=list(workbook.active.values)
 if not any('LME Daily Closing Stock' in str(cell) for row in rows for cell in row):raise ValueError('Not daily LME closing-stock report')
 header=next((row for row in rows if 'BusinessDate' in row),None)
 if header is None:raise ValueError('LME date header changed')
 positions={str(cell):index for index,cell in enumerate(header) if cell is not None}
 if not CODES<=set(positions):raise ValueError('LME metal universe changed')
 observed=[];dates=set()
 for row in rows:
  stamp=row[positions['BusinessDate']]
  if not isinstance(stamp,datetime):continue
  day=stamp.date().isoformat()
  if day in dates or stamp.time()!=datetime.min.time():raise ValueError('LME date duplication/time')
  dates.add(day);total=number(row[positions['Total']]);parts=[]
  for code in sorted(CODES):
   value=number(row[positions[code]])
   if value<0:raise ValueError('Negative LME stock')
   parts.append(value);observed.append(record(code+':'+day,dict(tradeDate=day,futureCode=code,inventoryClose=float(value))))
  if abs(sum(parts)-total)>number('0.00001'):raise ValueError('LME total/metal sum mismatch')
 if not observed:raise ValueError('No LME daily stocks')
 return observed


def collect(conn,client=None):
 from urllib.parse import urljoin
 from . import remaining_worker as official,remaining_macro_parsers as p
 official.HOSTS.add('www.lme.com')
 landing='https://www.lme.com/Market-data/Reports-and-data/Warehouse-and-stocks-reports/Stocks-summary'
 raw=official.public_get(landing,client);tree,*_=p.document(raw);candidates=[]
 for node in tree.xpath('//a[@href]'):
  title=' '.join(node.itertext());match=re.search(r'Stocks ([A-Za-z]+) (20\d{2})',title)
  if match and node.get('href').lower().endswith('.xlsx'):
   when=datetime.strptime(match[1]+' '+match[2],'%B %Y');candidates.append((when,urljoin(landing,node.get('href'))))
 if not candidates:raise ValueError('Latest LME public workbook not found')
 url=max(candidates)[1];raw=official.public_get(url,client);rows=parse(raw);days=sorted({row['data']['tradeDate'] for row in rows})
 if (date.today()-date.fromisoformat(days[-1])).days>90:raise ValueError('Latest public LME observation stale')
 batches=[]
 try:
  licensed=cache._rows(conn,"SELECT DISTINCT scope_key FROM open_supplementary_batch WHERE product_id=289 AND source_name='LME:licensed-warehouse-export'")
  if licensed:raise ValueError('Licensed warehouse authority configured; do not downgrade to public global summary')
  for code in sorted(CODES):batches.append(cache.publish(conn,289,[row for row in rows if row['data']['futureCode']==code],scope_kind='future',scope_key=code,start=days[0],end=days[-1],source='LME:official-public-closing-stock',method='daily-public-global-metal-close-tonnes-v1',evidence={'url':url,'sha256':hashlib.sha256(raw).hexdigest()},units={'inventoryClose':'metric_tonnes;global_all_warehouse_all_shape_total'},ttl=604800,commit=False))
  conn.commit()
 except BaseException:conn.rollback();raise
 return official.quality(len(rows),days[0],days[-1],'LME official public closing stock','daily-public-global-metal-close-tonnes-v1',observed_at=min(batch['observed_at'] for batch in batches),valid_until=min(batch['valid_until'] for batch in batches))
