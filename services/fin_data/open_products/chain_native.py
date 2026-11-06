"""Issuer-disclosed product relationships, with literal PDF evidence and own IDs."""
from __future__ import annotations
from datetime import date
import hashlib,json,re,time,uuid
from .supplementary_cache import canonical,_rows
DDL='''CREATE TABLE IF NOT EXISTS open_chain_snapshot(version_id VARCHAR(32) PRIMARY KEY,
 document_id VARCHAR(64) NOT NULL,stock_code VARCHAR(10) NOT NULL,published_date VARCHAR(10) NOT NULL,
 period_end VARCHAR(10) NOT NULL,recorded_at DOUBLE NOT NULL,valid_until DOUBLE NOT NULL,
 body_json LONGTEXT NOT NULL,body_hash VARCHAR(64) NOT NULL,product_count INTEGER NOT NULL,relation_count INTEGER NOT NULL)'''
LATEST='NOT EXISTS(SELECT 1 FROM open_chain_snapshot n WHERE n.document_id=c.document_id AND n.stock_code=c.stock_code AND (n.recorded_at>c.recorded_at OR (n.recorded_at=c.recorded_at AND n.version_id>c.version_id)))'


def migrate(conn):
 conn.execute(DDL)
 from core.db_config import is_mysql
 for name,cols in [('ix_chain_source','stock_code,published_date'),('ix_chain_revision','document_id,stock_code,recorded_at')]:
  if is_mysql():
   if not _rows(conn,'SHOW INDEX FROM open_chain_snapshot WHERE Key_name=%s',(name,)):conn.execute('CREATE INDEX '+name+' ON open_chain_snapshot('+cols+')')
  else:conn.execute('CREATE INDEX IF NOT EXISTS '+name+' ON open_chain_snapshot('+cols+')')
 conn.commit()


def code(name):return 'invstbot:product:'+hashlib.sha256(name.encode()).hexdigest()[:20]


def extract(body):
 text=body['content'];compact=re.sub(r'\s+','',text)
 match=re.search(r'公司主要业务(?:是|为)([^。；]{2,80}?)的生产与销售',compact)
 if not match:raise ValueError('No explicit primary-product manufacturing statement')
 products=[name.strip() for name in re.split(r'及|、|和',match[1]) if 1<len(name.strip())<25]
 if not products or len(products)>10:raise ValueError('Ambiguous issuer product list')
 nodes={name:dict(productCode=code(name),productName=name,productLevel=1) for name in products};relations=[];evidence=[]
 def edge(product,related,kind,direction,quote):
  nodes.setdefault(related,dict(productCode=code(related),productName=related,productLevel=1))
  relation=dict(productCode=code(product),productName=product,relatedCode=code(related),relatedName=related,primaryType='P',relatedType=kind,relationship=direction)
  if relation not in relations:relations.append(relation);evidence.append(dict(product=product,related=related,kind=kind,quote=quote,compactStart=compact.index(quote)))
 for product in products:
  for material in re.finditer(re.escape(product)+r'用([\u3400-\u9fff]{2,12})采取[^。；]{1,180}',compact):
   edge(product,material[1],'M',-1,material[0])
 channels=re.search(r'公司产品通过([^。]{1,60}?)渠道进行销售',compact)
 if channels:
  for name in re.split('和|及|、',channels[1]):
   channel=name+'渠道'
   for product in products:edge(product,channel,'D',1,channels[0])
 if not relations:raise ValueError('No explicitly stated upstream/channel relation')
 return list(nodes.values()),relations,evidence


def publish(conn,body,*,ttl=604800):
 if not body.get('stockCode') or not body.get('reportPeriodEnd'):raise ValueError('Issuer/report metadata missing')
 if not 0<ttl<=604800:raise ValueError('TTL bound')
 nodes,relations,evidence=extract(body)
 facts=dict(products=nodes,relations=relations,evidence=evidence,offsetConvention='whitespace-elided Unicode character offset',stockCode=body['stockCode'],stockName=body.get('stockName',''),publishDate=date.fromisoformat(body['date']).isoformat(),reportDateEnd=date.fromisoformat(body['reportPeriodEnd']).isoformat(),documentId=str(body['announcementId']),sourceUrl=body.get('sourceUrl'),sourceTextSha256=hashlib.sha256(body['content'].encode()).hexdigest(),method='issuer-explicit-product-material-channel-v1')
 encoded=canonical(facts);version=uuid.uuid4().hex;now=time.time()
 try:
  conn.execute('INSERT INTO open_chain_snapshot VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',(version,facts['documentId'],facts['stockCode'],facts['publishDate'],facts['reportDateEnd'],now,now+ttl,encoded,hashlib.sha256(encoded.encode()).hexdigest(),len(nodes),len(relations)));conn.commit()
 except BaseException:conn.rollback();raise
 return dict(row_count=len(nodes)+len(relations),coverage_start=facts['publishDate'],coverage_end=facts['publishDate'],observed_at=now,valid_until=now+ttl)


def read(conn,number,query):
 where=LATEST;params=[]
 if number==280:
  stocks=query['stockCodes']
  if not 1<=len(stocks)<=20 or len(stocks)!=len(set(stocks)) or any(not re.fullmatch(r'\d{6}',x) for x in stocks):raise ValueError('Canonical six-digit equity selectors required')
  where+=' AND c.stock_code IN ('+','.join('%s' for _ in stocks)+')';params.extend(stocks)
  for key,comparison in [('beginDate','>='),('endDate','<=')]:
   if query.get(key):where+=' AND c.published_date'+comparison+'%s';params.append(query[key])
 else:
  if not query.get('productCode') and not query.get('productName'):raise ValueError('Product selector required for native subset')
  for key in ('productCode','productName'):
   if query.get(key):
    value=query[key]
    if not isinstance(value,str) or not value or len(value)>128:raise ValueError('Invalid product selector')
    where+=" AND c.body_json LIKE %s ESCAPE '!'";params.append('%'+value.replace('!','!!').replace('%','!%').replace('_','!_')+'%')
 rows=_rows(conn,'SELECT c.* FROM open_chain_snapshot c WHERE '+where+' ORDER BY c.published_date,c.stock_code,c.document_id',tuple(params))
 if not rows:raise LookupError('No verified issuer chain disclosures for this selector')
 output=[];seen=set()
 for row in rows:
  if row['valid_until']<=time.time() or hashlib.sha256(row['body_json'].encode()).hexdigest()!=row['body_hash']:raise LookupError('Latest chain disclosure expired/corrupt')
  body=json.loads(row['body_json'])
  if len(body['products'])!=row['product_count'] or len(body['relations'])!=row['relation_count']:raise LookupError('Chain manifest incomplete')
  if number==278:items=body['products']
  elif number==279:items=body['relations']
  else:items=[dict(stockCode=body['stockCode'],stockName=body['stockName'],publishDate=body['publishDate'],reportDateEnd=body['reportDateEnd'],**{key:value for key,value in rel.items() if key not in ('primaryType','relationship')},relationship=str(rel['relationship'])) for rel in body['relations']]
  for item in items:
   if number!=280:
    if query.get('productCode') and item['productCode']!=query['productCode']:continue
    if query.get('productName') and item['productName']!=query['productName']:continue
   key=canonical(item)
   if key not in seen:output.append(item);seen.add(key)
 total=len(output);page,size=query.get('pageNum',1),query.get('pageSize',100)
 if number!=278:output=output[(page-1)*size:page*size]
 else:size=max(100,len(output))
 return dict(source='native_chain_v1',product=number,items=output,total=total,page=page,page_size=size,methods=['issuer-explicit-product-material-channel-v1'])
