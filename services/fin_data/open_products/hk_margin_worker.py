"""Offline primary-source HK/margin collectors. Fixed hosts and bounded parsing."""
from __future__ import annotations
import argparse,hashlib,json,sys
from pathlib import Path
from datetime import date
from urllib.parse import urljoin,urlsplit
import httpx
from . import hk_margin_native as native,supplementary_cache as cache
from core.db_connection import get_connection
HK='https://www.hkex.com.hk'
NAMES=HK+'/Services/Trading/Securities/Securities-Lists/Designated-Securities-Eligible-for-Short-Selling?sc_lang=en'
NEW='https://www2.hkexnews.hk/New-Listings/New-Listing-Information/Main-Board?sc_lang=en'
MS='https://www.mszq.com/service/rzrq/notice'
HOSTS={'www.hkex.com.hk','www2.hkexnews.hk','www1.hkexnews.hk','www.mszq.com','www.glms.com.cn','www.sse.com.cn','basic.10jqka.com.cn','push2.eastmoney.com','push2delay.eastmoney.com'}


def fetch(url,client):
 for _ in range(4):
  part=urlsplit(url)
  if part.scheme!='https' or part.hostname not in HOSTS or part.username or part.password or part.port not in (None,443):raise ValueError('Unreviewed financial publisher URL')
  with client.stream('GET',url,headers={'User-Agent':'Mozilla/5.0','Referer':'https://'+part.hostname+'/'},timeout=30,follow_redirects=False) as response:
   if response.status_code in {301,302,303,307,308}:url=urljoin(url,response.headers['location']);continue
   response.raise_for_status();content=bytearray()
   for chunk in response.iter_bytes():
    content.extend(chunk)
    if len(content)>6000000:raise ValueError('Public source body budget')
   if not content:raise ValueError('Empty public source')
   return bytes(content)
 raise ValueError('Financial publisher redirect budget')


def collect(conn,kind,client,*,stock_code=None,year=None):
 evidence=[]
 if kind=='rates':
  raw=fetch(MS,client);tree=native.document(raw)
  links=[]
  for anchor in tree.xpath('//a[@href]'):
   if '可充抵保证金证券、标的券调整通知' not in anchor.text_content():continue
   target=urljoin(MS,anchor.get('href'))
   if target not in links:links.append(target)
  if not links:raise ValueError('Latest broker notices unavailable')
  authority=native.masters(conn);records=[];newest=None
  for target in links[:8]:
   body=fetch(target,client);day,rows=native.margin_notice(body,authority);newest=max(day,newest or day)
   records.extend(rows);evidence.append({'url':target,'sha256':hashlib.sha256(body).hexdigest()})
  if (date.today()-date.fromisoformat(newest)).days>10:raise ValueError('Broker publication watermark stale')
  return native.publish(conn,103,records,'minsheng-public-collateral-adjustments',evidence)
 if kind=='targets':
  authority=native.masters(conn);records=[];days=[]
  for category in (1,2):
   url='https://www.sse.com.cn/services/tradingservice/margin/info/againstmargin/data_'+str(960+category)+'.js'
   raw=fetch(url,client);day,rows=native.sse_targets(raw,category,authority);days.append(day);records.extend(rows);evidence.append({'url':url,'sha256':hashlib.sha256(raw).hexdigest(),'as_of':day})
  if len(set(days))!=1 or (date.today()-date.fromisoformat(days[0])).days>5:raise ValueError('SSE target-list watermark mismatch/stale')
  # Current latest membership is known; original entry/exit dates are not.
  return native.publish(conn,104,records,'SSE-official-margin-targets',evidence,ttl=172800,as_of=days[0])
 if kind=='shares':
  authority=native.masters(conn,'HK');symbol=stock_code+'.HK'
  if symbol not in authority:raise ValueError('Governed HK equity required')
  url='https://basic.10jqka.com.cn/176/HK'+str(int(stock_code)).zfill(4)+'/equity.html'
  raw=fetch(url,client);records=native.hk_share_changes(raw,authority[symbol]);records=[row for row in records if row['data']['changeDate']>='2020-01-01']
  return native.publish(conn,185,records,'THS-public-HK-ordinary-share-history',[{'url':url,'sha256':hashlib.sha256(raw).hexdigest()}])
 if kind=='names':
  raw=fetch(NAMES,client);directory=native.short_directory(raw)
  if (date.today()-date.fromisoformat(directory[0]['update'])).days>14:raise ValueError('HK official directory stale')
  authority=native.masters(conn,'HK');records=[];memo={}
  candidates=[(i,row) for i,row in enumerate(directory[:-1]) if 'Change' in row['remark'] and 'Name' in row['remark']][:24]
  for i,event in candidates:
   before=directory[i+1];pair=[]
   for entry in (event,before):
    url=urljoin(HK,entry['path'])
    if url not in memo:memo[url]=fetch(url,client)
    pair.append(memo[url])
   records.extend(native.name_changes(*pair,event,before,authority))
   evidence.append({'effective':event['effective'],'update':event['update'],'after':hashlib.sha256(pair[0]).hexdigest(),'before':hashlib.sha256(pair[1]).hexdigest()})
  return native.publish(conn,174,records,'HKEX-official-designated-stock-name-events',evidence,ttl=172800)
 if kind=='transfers':
  year=year or date.today().year
  if not 2020<=year<=date.today().year:raise ValueError('Annual report year scope')
  raw=fetch(NEW,client);tree=native.document(raw)
  links={urljoin(NEW,href) for href in tree.xpath('//a/@href') if href.endswith('/Main/NLR'+str(year)+'_Eng.xlsx')}
  if len(links)!=1:raise ValueError('Explicit supported annual Main Board workbook unavailable')
  url=links.pop();raw=fetch(url,client);records=native.listing_transfers(raw,year,native.masters(conn,'HK'))
  return native.publish(conn,175,records,'HKEX-official-new-listing-report',[{'url':url,'sha256':hashlib.sha256(raw).hexdigest()}],ttl=172800)
 raise ValueError('Unknown finite collector')


def main(argv=None):
 parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='kind',required=True)
 for name in ('rates','targets','names','transfers','universe'):sub.add_parser(name)
 share=sub.add_parser('shares');share.add_argument('--stock-code',required=True)
 args=parser.parse_args(argv);conn=None
 try:
  conn=get_connection()
  if args.kind=='universe':
   output={'complete':True,'members':[{'scope_id':code,'stock_code':code} for code in sorted(row['code'] for row in native.masters(conn,'HK').values())]}
  else:
   with httpx.Client() as client:output=collect(conn,args.kind,client,stock_code=getattr(args,'stock_code',None))
  print(json.dumps(output,ensure_ascii=False));return 0
 except Exception as exc:
  print(json.dumps({'quality':{'status':'failed','complete':False,'row_count':0},'error_type':type(exc).__name__}));return 1
 finally:
  if conn is not None:conn.close()
if __name__=='__main__':raise SystemExit(main())
