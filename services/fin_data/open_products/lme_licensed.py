"""Fixed LME warehouse-export adapter; requires an operator-held redistribution grant.

The input format is the official LME Warehouse Stock Movements guide, not an
unreviewed proxy. No credential, purchase or permission is manufactured here.
"""
from __future__ import annotations
from datetime import date,datetime
from collections import defaultdict
import hashlib,io
from openpyxl import load_workbook
from . import lme_native
from .remaining_macro_parsers import number,record
from . import supplementary_cache as cache

HEADERS=('Report Date','Metal','Metal Name','Shape','Country','City','Opening Stock','Delivered In','Delivered Out','Closing Stock','On Warrant','Cancelled Warrant')


def parse(raw):
 workbook=load_workbook(io.BytesIO(raw),data_only=True,read_only=True)
 if len(workbook.sheetnames)!=1:raise ValueError('Licensed LME export must contain one reviewed report')
 rows=list(workbook.active.values);header=next((row for row in rows if set(HEADERS)<=set(str(x).strip() for x in row if x is not None)),None)
 if header is None:raise ValueError('Official LME warehouse export schema changed')
 pos={str(value).strip():i for i,value in enumerate(header) if value is not None};groups=defaultdict(lambda:[number(0)]*6);seen=set()
 for row in rows[rows.index(header)+1:]:
  when=row[pos['Report Date']]
  if when is None:continue
  if isinstance(when,datetime):day=when.date().isoformat()
  else:day=date.fromisoformat(str(when)).isoformat()
  code=row[pos['Metal']]
  if code not in lme_native.CODES:raise ValueError('Unknown official LME metal code')
  country,city,shape=(str(row[pos[field]] or '').strip() for field in ('Country','City','Shape'))
  if not country or not city or not shape:raise ValueError('Missing actual warehouse geography/shape')
  key=(day,code,country,city,shape)
  if key in seen:raise ValueError('Duplicate warehouse shape observation')
  seen.add(key);values=[number(row[pos[field]]) for field in HEADERS[6:]]
  opening,inbound,outbound,closing,valid,cancelled=values
  if min(values)<0 or abs(opening+inbound-outbound-closing)>number('.00001') or abs(valid+cancelled-closing)>number('.00001'):raise ValueError('LME warehouse stock accounting mismatch')
  group=groups[(day,code,country,city)]
  for i,value in enumerate(values):group[i]+=value
 if not groups:raise ValueError('No warehouse observations')
 fields=('inventoryOpen','inboundQuantity','outboundQuantity','inventoryClose','validWarehouseReceipt','cancelledWarehouseReceipt')
 return [record(':'.join(key),dict(tradeDate=key[0],futureCode=key[1],countryRegion=key[2],warehouseLocation=key[3],**{field:float(value) for field,value in zip(fields,values)})) for key,values in sorted(groups.items())]


def ingest(conn,raw,grant):
 if grant.get('licensor')!='LME' or grant.get('commercial_redistribution') is not True or not isinstance(grant.get('license_reference'),str) or not grant['license_reference'].strip() or 'daily_warehouse_stocks' not in grant.get('products',[]):raise ValueError('Official commercial redistribution grant required')
 expires=date.fromisoformat(grant['valid_until'])
 if expires<date.today():raise ValueError('License expired')
 digest=hashlib.sha256(raw).hexdigest()
 if grant.get('source_sha256')!=digest:raise ValueError('Grant/source artifact digest mismatch')
 rows=parse(raw);days=sorted({row['data']['tradeDate'] for row in rows})
 if (date.today()-date.fromisoformat(days[-1])).days>10:raise ValueError('Licensed source is stale, not a fresh daily feed')
 ttl=min(604800,max(1,(datetime.combine(expires,datetime.max.time())-datetime.now()).total_seconds()))
 batches=[]
 try:
  for code in sorted({row['data']['futureCode'] for row in rows}):
   selected=[row for row in rows if row['data']['futureCode']==code]
   batches.append(cache.publish(conn,289,selected,scope_kind='future',scope_key=code,start=min(row['data']['tradeDate'] for row in selected),end=max(row['data']['tradeDate'] for row in selected),source='LME:licensed-warehouse-export',method='licensed-official-city-sum-shapes-tonnes-v1',evidence={'source_sha256':digest,'license_reference':grant['license_reference'],'guide':'https://www.lme.com/-/media/Files/Data/Accessing-market-data/Historical-data/LME-Warehouse--Stock-Movements.pdf'},units={'quantities':'metric_tonnes','geography':'source_country_city','shape':'summed_within_same_official_metal_and_city'},ttl=ttl,commit=False))
  conn.commit()
 except BaseException:conn.rollback();raise
 from .remaining_worker import quality
 return quality(len(rows),days[0],days[-1],'LME licensed original warehouse export','licensed-official-city-sum-shapes-tonnes-v1',observed_at=min(batch['observed_at'] for batch in batches),valid_until=min(batch['valid_until'] for batch in batches))
