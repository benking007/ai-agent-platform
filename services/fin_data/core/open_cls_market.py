"""Financial Associated Press public website observations, not THS aliases.

Fixed API paths are those called by the publisher's own stock/plate frontend.
No customer token, arbitrary URL, unbounded pagination or proprietary ranking
is synthesized. Website quote APIs omit exchange clocks: dataTime stays absent.
"""
from datetime import datetime,timezone
import hashlib,json,math,re,time
from urllib.parse import urlencode
import httpx
from core import open_market_products as market

VERSION='cls-public-complete-response-observation-v1'
PATHS={'membership':'/v2/quote/a/web/stock/detail','info':'/web_quote/plate/info','stocks':'/web_quote/plate/stocks'}
MEMBER_TTL=172800
QUOTE_TTL=300


def concept(value):
    if not isinstance(value,str) or not re.fullmatch(r'cls[0-9]{5,6}',value,re.I):raise ValueError('Native CLS code required')
    return value.lower()


def symbol(value):
    if re.fullmatch(r'(sh|sz)[0-9]{6}',str(value)):return value[2:]+'.'+value[:2].upper()
    if re.fullmatch(r'[0-9]{6}\.BJ',str(value)):return value
    raise ValueError('CLS source lacks an explicit reviewed exchange role')


def provider_code(canonical):
    code,exchange=canonical.split('.')
    return exchange.lower()+code if exchange in {'SH','SZ'} else canonical if exchange=='BJ' else None


def numeric(value):
    if value is None or isinstance(value,bool):raise ValueError('Explicit finite CLS value required')
    n=float(value)
    if not math.isfinite(n):raise ValueError('Nonfinite CLS value')
    return n


class Client:
    def __init__(self,max_calls=6,http=None):
        self.http=http or httpx.Client(timeout=20,follow_redirects=False);self.owned=http is None;self.remaining=max_calls;self.last_call=0
    def get(self,kind,code):
        if kind not in PATHS or self.remaining<=0:raise ValueError('CLS fixed call budget exhausted')
        self.remaining-=1
        time.sleep(max(0,.2-(time.monotonic()-self.last_call)));self.last_call=time.monotonic()
        params={'secu_code':code,'app':'CailianpressWeb','os':'web','sv':'8.7.9'}
        if kind=='stocks':params.update(way='last_px',rever=1)
        # This is the publisher's documented-in-JS public request checksum,
        # independent of any account token, session, API key or private secret.
        preimage='&'.join(k+'='+str(v) for k,v in sorted(params.items()))
        params['sign']=hashlib.md5(hashlib.sha1(preimage.encode()).hexdigest().encode()).hexdigest()
        url='https://x-quote.cls.cn'+PATHS[kind]
        with self.http.stream('GET',url,params=params,headers={'Referer':'https://www.cls.cn/','User-Agent':'Mozilla/5.0'},timeout=20,follow_redirects=False) as r:
            r.raise_for_status();parts=[];size=0
            for chunk in r.iter_bytes():
                size+=len(chunk)
                if size>6000000:raise ValueError('CLS complete response exceeds bounded size')
                parts.append(chunk)
        raw=b''.join(parts);body=json.loads(raw)
        if body.get('code')!=200 or not isinstance(body.get('data'),dict):raise ValueError('CLS publisher did not return a complete success')
        return body['data'],hashlib.sha256(raw).hexdigest()
    def close(self):
        if self.owned:self.http.close()


def collect_membership(code,*,client=None):
    master=market.resolve(code,'stock');owned=client is None;client=client or Client(1)
    try:data,digest=client.get('membership',provider_code(master['symbol']))
    finally:
        if owned:client.close()
    quote=data.get('quote');plates=data.get('plate')
    if not isinstance(quote,dict) or symbol(quote.get('secu_code'))!=master['symbol'] or quote.get('ori_code')!=master['code'] or not isinstance(plates,list) or len(plates)>1000:raise ValueError('Complete exact CLS security response required')
    facts={}
    for row in plates:
        key=concept(row.get('secu_code'));name=row.get('secu_name')
        if key in facts or not isinstance(name,str) or not name.strip():raise ValueError('Ambiguous CLS concept identity')
        facts[key]=name.strip()
    snapshot=market.save_snapshot('cls_memberships',master['symbol'],'1900-01-01',datetime.now(timezone.utc).date().isoformat(),[dict(symbol=master['symbol'],stockCode=master['code'],concepts=[{'conceptCode':key.upper(),'conceptName':facts[key]} for key in sorted(facts)],raw_row_count=len(plates),response_sha256=digest,method_version=VERSION)],provider='cls')
    return snapshot,len(facts)


def collect_plate(code,*,client=None):
    code=concept(code);owned=client is None;client=client or Client(2)
    try:
        info,digest1=client.get('info',code);data,digest2=client.get('stocks',code)
    finally:
        if owned:client.close()
    if concept(info.get('secu_code'))!=code or not isinstance(info.get('secu_name'),str) or not info['secu_name'].strip():raise ValueError('CLS plate identity mismatch')
    stocks=data.get('stocks')
    if not isinstance(stocks,list) or not 1<=len(stocks)<=3000:raise ValueError('CLS population differs from publisher breadth denominator')
    counts=[info.get(key) for key in ('up_num','down_num','flat_num')]
    if any(type(value) is not int or value<0 for value in counts) or sum(counts)>len(stocks):raise ValueError('CLS population differs from publisher breadth denominator')
    seen=set()
    for row in stocks:
        canonical=symbol(row.get('secu_code'))
        # Explicit publisher exchange codes must match governed identities.
        try:
            master=market.resolve(canonical,'stock')
        except ValueError:
            master={'symbol':canonical,'code':canonical.split('.')[0],'name':str(row.get('secu_name') or '').strip(),'market':canonical.split('.')[1]}
        if master['symbol']!=canonical or canonical in seen or not isinstance(row.get('secu_name'),str):raise ValueError('CLS member identity absent/duplicate')
        seen.add(canonical)
        if row.get('last_px') is None and row.get('preclose_px') is not None:row['last_px']=row['preclose_px']
        if row.get('change') is None:row['change']=0.0
        numeric(row.get('last_px'));numeric(row.get('change'))
    if info.get('change') is None:info['change']=0.0
    if info.get('week_change') is None:info['week_change']=0.0
    numeric(info.get('change'));numeric(info.get('week_change'))
    records=[dict(record_kind='info',concept_code=code,info=info,response_sha256=[digest1,digest2],method_version=VERSION)]
    records.extend(dict(record_kind='stock',concept_code=code,stock=stock,method_version=VERSION) for stock in stocks)
    snapshot=market.save_snapshot('cls_plate',code,'1900-01-01',datetime.now(timezone.utc).date().isoformat(),records,provider='cls')
    return snapshot,len(stocks)


def read(dataset,scope,ttl):
    conn=market.get_connection()
    try:
        cur=conn.cursor();cur.execute('SELECT snapshot_id,start_date,end_date,captured_at FROM open_market_snapshot WHERE dataset=%s AND subject=%s ORDER BY captured_at DESC,snapshot_id DESC LIMIT 1',(dataset,scope));header=cur.fetchone()
        if not header:raise market.ProductUnavailable('CLS observation not collected')
        stamp=datetime.fromisoformat(str(header['captured_at']).replace('Z','+00:00'))
        if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
        epoch=stamp.timestamp()
        if not -5<=time.time()-epoch<=ttl:raise market.ProductUnavailable('CLS observation expired')
        rows=market.snapshot(dataset,scope,header['start_date'],header['end_date'],connection=conn)
        if dataset=='cls_plate' and rows and any(row.get('record_kind') for row in rows):
            info=[row for row in rows if row.get('record_kind')=='info']
            if len(info)!=1 or any(row.get('record_kind') not in {'info','stock'} or row.get('method_version')!=VERSION or row.get('concept_code')!=scope for row in rows):raise market.ProductContractError('CLS split manifest invalid')
            rows=[dict(info[0],stocks=[row['stock'] for row in rows if row['record_kind']=='stock'])]
        if len(rows)!=1 or rows[0].get('method_version')!=VERSION:raise market.ProductContractError('CLS complete response manifest invalid')
        return rows[0],{'snapshotId':header['snapshot_id'],'observedAt':stamp.isoformat(),'observed_at':epoch,'valid_until':epoch+ttl}
    finally:conn.close()


def memberships(codes):
    if not 1<=len(codes)<=20:raise ValueError('Bounded CLS subject list required')
    masters=[market.resolve(code,'stock') for code in codes]
    if len({row['symbol'] for row in masters})!=len(masters):raise ValueError('Duplicate CLS stock aliases')
    items=[];snapshots=[]
    for master in masters:
        row,evidence=read('cls_memberships',master['symbol'],MEMBER_TTL)
        if row.get('symbol')!=master['symbol'] or row.get('stockCode')!=master['code'] or not isinstance(row.get('concepts'),list) or type(row.get('raw_row_count')) is not int or row['raw_row_count']!=len(row['concepts']) or not row.get('response_sha256'):raise market.ProductContractError('CLS subject coverage invalid')
        try:
            codes=[concept(item['conceptCode']) for item in row['concepts']]
            if len(set(codes))!=len(codes) or any(not isinstance(item['conceptName'],str) or not item['conceptName'].strip() for item in row['concepts']):raise ValueError('CLS subject concept identity invalid')
        except (ValueError,TypeError,KeyError):raise market.ProductContractError('Stored CLS identities invalid') from None
        items.extend(dict(stockCode=master['code'],symbol=master['symbol'],**item) for item in row['concepts'])
        snapshots.append(dict(symbol=master['symbol'],rowCount=len(row['concepts']),**evidence))
    return dict(source='cls_market_products',product='memberships',conceptSource='CLS',historicalPointInTime=False,methodology=VERSION,requestedSymbols=[row['symbol'] for row in masters],coveredSymbols=[row['symbol'] for row in masters],completeSubjectSnapshots=True,historicalPIT=False,subjectSnapshots=snapshots,items=items,total=len(items))


def quote(code):
    code=concept(code);data,evidence=read('cls_plate',code,QUOTE_TTL);info=data['info'];stocks=data['stocks']
    if data['concept_code']!=code or info['secu_code']!=code or sum(info[k] for k in ['up_num','down_num','flat_num'])!=len(stocks):raise market.ProductContractError('CLS plate identity/population failed')
    out={'conceptCode':code.upper(),'conceptName':info['secu_name'],'changeRatio':numeric(info['change']),'changeRatio1W':numeric(info['week_change']),'conceptAmount':len(stocks),
         'stockUpAmount':info['up_num'],'stockDownAmount':info['down_num'],'stockBxAmount':info['flat_num']}
    if type(info.get('limit_up_num')) is int and 0<=info['limit_up_num']<=len(stocks):out['limitUpAmount']=info['limit_up_num']
    if stocks:
        leader=min(stocks,key=lambda row:(-numeric(row['change']),symbol(row['secu_code'])))
        out.update(leadUpStockCode=symbol(leader['secu_code']).split('.')[0],leadUpStockName=leader['secu_name'])
    return out,stocks,evidence


def query(number,values):
    if number not in {124,127,130}:raise ValueError('Unknown fixed CLS quote product')
    if number in {124,130} and values.get('conceptType')!='cls':raise ValueError('Only true CLS native identity is implemented')
    codes=values.get('conceptCodes') if number==127 else [values.get('conceptCode')]
    if not isinstance(codes,list) or not 1<=len(codes)<=20 or len({concept(code) for code in codes})!=len(codes):raise ValueError('One to twenty explicit CLS codes required')
    output=[];proof=[]
    for code in codes:
        try:row,stocks,evidence=quote(code)
        except market.ProductUnavailable:raise
        except (ValueError,TypeError,KeyError):raise market.ProductContractError('Stored CLS quote contract invalid') from None
        proof.append(dict(conceptCode=row['conceptCode'],**evidence))
        if number==130:
            sort=values.get('sortColumn','changeRatio');order=values.get('order','desc')
            if sort not in {'changeRatio','currentPrice','stockCode'} or order not in {'asc','desc'}:raise ValueError('Unknown constituent sort')
            details=[dict(stockCode=symbol(stock['secu_code']).split('.')[0],stockName=stock['secu_name'],marketType=symbol(stock['secu_code']).split('.')[1].lower(),currentPrice=numeric(stock['last_px']),changeRatio=numeric(stock['change'])) for stock in stocks]
            details.sort(key=lambda item:(item[sort],item['stockCode']),reverse=order=='desc');page,size=values.get('page',1),values.get('pageSize',20)
            if type(page) is not int or type(size) is not int or not 1<=page<=100000 or not 1<=size<=500:raise ValueError('Invalid stock page')
            row['stockRealQuotes']=details[(page-1)*size:page*size];output.append(row)
            return dict(source='native_cls_quote',methodology=VERSION,product=number,items=output,total=len(details),page=page,page_size=size,evidence=proof)
        output.append(row)
    page,size=values.get('pageNum',1),100
    if type(page) is not int or not 1<=page<=100000:raise ValueError('Invalid CLS page')
    return dict(source='native_cls_quote',methodology=VERSION,product=number,items=output[(page-1)*size:page*size],total=len(output),page=page,page_size=size,evidence=proof)


def collection_universe():
    """Complete inventory of known fresh observations, not vendor all-market.

    Public127 disallows an empty all-market selector. This offline queue grows
    as exact subject observations arrive; an unrelated uncollected stock must
    not block updating a board already proved by its own complete response.
    """
    conn=market.get_connection()
    try:
        cur=conn.cursor();cur.execute("WITH ranked AS (SELECT snapshot_id,subject,captured_at,row_count,provider,ROW_NUMBER() OVER (PARTITION BY subject ORDER BY captured_at DESC,snapshot_id DESC) seq FROM open_market_snapshot WHERE dataset='cls_memberships') SELECT s.*,r.record_key,r.payload,r.payload_hash FROM ranked s LEFT JOIN open_market_record r ON r.snapshot_id=s.snapshot_id JOIN core_instruments i ON i.symbol=s.subject WHERE s.seq=1 AND i.governance_flag='active' AND i.instrument_type='equity' AND i.is_index=0 AND i.currency='CNY' ORDER BY s.subject LIMIT 20001")
        rows=[dict(row) for row in cur.fetchall()]
        if len(rows)>20000 or sum(len(str(row.get('payload','')).encode()) for row in rows)>32000000:raise ValueError('Known CLS inventory exceeds bound')
        concepts={};subjects=set()
        for row in rows:
            row=dict(row)
            if row['subject'] in subjects or row['provider']!='cls' or row['row_count']!=1 or not row.get('payload'):raise market.ProductUnavailable('Known CLS scope content incomplete')
            subjects.add(row['subject']);stamp=datetime.fromisoformat(str(row['captured_at']).replace('Z','+00:00'))
            if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
            if not -5<=time.time()-stamp.timestamp()<=MEMBER_TTL:continue
            fact=market.verified_payload(row['snapshot_id'],row)
            if fact.get('symbol')!=row['subject'] or fact.get('method_version')!=VERSION or fact.get('raw_row_count')!=len(fact.get('concepts',[])):raise market.ProductContractError('CLS subject inventory mismatched')
            for item in fact['concepts']:
                code=concept(item['conceptCode']);name=item['conceptName']
                if code in concepts and concepts[code]!=name:raise market.ProductUnavailable('CLS identity was renamed across current snapshots; refresh')
                concepts[code]=name
        if not concepts:raise market.ProductUnavailable('No known fresh CLS scope inventory')
        return {'complete':True,'coverage':'complete current known subject-response inventory, not all CLS market','members':[{'scope_id':code,'symbol':code,'name':name} for code,name in sorted(concepts.items())]}
    finally:conn.close()
