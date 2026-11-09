"""Issuer announcement facts, extracted offline from the original official PDF.

Each result is one literal issuer disclosure, not a guessed normalized legal
case, contract counterparty or transaction value. The data boundary is the
governed local announcement catalog. No LLM performs extraction/publication.
"""
from datetime import date,datetime,timedelta,timezone
import hashlib,json,re,time,math
from urllib.parse import urlsplit
from pydantic import BaseModel,Field,model_validator

VERSION='issuer-official-disclosure-excerpt-v1'
PROFILES={
 63:('年报主要客户供应商',r'20\d{2}年?年度报告',{'publishDate':'observed_date','reportPeriodEnd':'report_period',
      'supplierPurchaseRatio':'supplierPurchaseRatio','customerSalesRatio':'customerSalesRatio',
      'totalSupplierPurchase':'totalSupplierPurchase','totalCustomerSales':'totalCustomerSales'}),
 95:('违规处罚',r'行政处罚|处罚决定|监管措施|纪律处分',{'date':'observed_date','violationAction':'excerpt'}),
 96:('重大合同',r'重大合同|重大经营合同|重大销售合同|重大采购合同|中标.*重大',{'publishDate':'observed_date','eventContent':'excerpt','source':'source_url'}),
 98:('诉讼仲裁',r'诉讼|仲裁',{'announceDate':'observed_date','eventContent':'excerpt','infoSource':'source_url'}),
 109:('配股发行',r'配股发行公告',{'announceDate':'observed_date','rightsRatio':'rightsRatio','rightsPrice':'rightsPrice','currencyCode':'currencyCode','recordDate':'recordDate','rightsShares':'rightsShares'}),
 112:('配股认购结果',r'配股发行结果公告',{'announceDate':'announceDate','rightsSharesActual':'rightsSharesActual','rightsProceeds':'rightsProceeds'}),
 114:('股本变动',r'注销完成.{0,10}股份变动',{'changeDate':'changeDate','sharesTotal':'sharesTotal'}),
 108:('关联交易',r'关联交易',{'announceDate':'observed_date','transactionIntro':'excerpt'}),
 117:('股份冻结',r'(股份|股权).{0,20}(冻结|解冻)|司法冻结',{'announceDate':'observed_date','remark':'excerpt'}),
 120:('吸收合并',r'吸收合并',{'planChangeDescription':'excerpt'}),
 121:('要约收购',r'要约收购',{'latestPublishDate':'observed_date','eventContent':'excerpt','source':'source_url'}),
}


def matches(number,title):
    return bool(re.search(PROFILES[number][1],title)) and not (number==63 and any(word in title for word in ('摘要','说明','议案','审核','审议','关于')))


class EventRequest(BaseModel):
    model_config={'extra':'forbid'}
    stockCode:str|None=None
    stockCodes:list[str]|None=Field(default=None,min_length=1,max_length=20)
    beginDate:date=date(2020,1,1)
    endDate:date|None=None
    pageNum:int=Field(default=1,ge=1,le=100000)
    pageSize:int=Field(default=100,ge=1,le=500)

    @model_validator(mode='after')
    def checked(self):
        if (self.stockCode is None)==(self.stockCodes is None):raise ValueError('Choose one stock selector')
        codes=self.stockCodes or [self.stockCode]
        if any(not re.fullmatch(r'[0-9]{6}(?:\.(?:SH|SZ|BJ))?',code) for code in codes) or len({code.upper() for code in codes})!=len(codes) or any(v.split('.')[0] in {x for x in codes if '.' not in x} for v in codes if '.' in v):raise ValueError('Invalid/duplicate stock roles')
        end=self.endDate or datetime.now(timezone(timedelta(hours=8))).date()
        if self.beginDate>end or self.beginDate<date(2020,1,1) or (end-self.beginDate).days>3660 or end>datetime.now(timezone(timedelta(hours=8))).date():raise ValueError('Invalid announcement window')
        return self


def extract(number,metadata,text,document_bytes):
    if number not in PROFILES:raise ValueError('Unknown fixed issuer event')
    symbol=metadata['symbol'];title=metadata['title'];published=date.fromisoformat(str(metadata['publish_date'])[:10]).isoformat()
    parsed=urlsplit(metadata['url'])
    if parsed.scheme!='https' or parsed.username or parsed.password or not parsed.hostname or not any(parsed.hostname==h or parsed.hostname.endswith('.'+h) for h in ('cninfo.com.cn','sse.com.cn','szse.cn','bse.cn')):raise ValueError('Official issuer publisher required')
    if not re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)',symbol) or not matches(number,title):raise ValueError('Issuer topic/role mismatch')
    compact=re.sub(r'\s+','',text[:8000])
    if not re.search(r'(?:证券|股票|公司)代码[:：]?'+symbol[:6]+r'(?!\d)',compact):raise ValueError('Original PDF issuer header does not match catalog')
    if len(text)<100 or '\ufffd' in text[:5000]:raise ValueError('Issuer PDF extraction invalid')
    # The excerpt remains verbatim. A title is not rewritten into an unverified
    # signed contract, final court judgment, monetary amount or legal role.
    raw={'ts_code':symbol,'observed_date':published,'title':title,'excerpt':text[:12000],
         'source_url':metadata['url'],'document_sha256':hashlib.sha256(document_bytes).hexdigest(),
         'announcement_id':str(metadata['ann_id']),'method_version':VERSION}
    if number in {109,112,114}:
        from financial_products.corporate_actions import extract as corporate
        raw.update(corporate(number,text))
        if number==114 and raw['changeDate']>published:raise ValueError('Completion date exceeds publication')
    if number==63:
        from financial_products.disclosures import extract as top5
        year=re.search(r'(20\d{2})年?年度报告',title)[1]
        if not re.search(year+r'年?年度报告',compact):raise ValueError('Annual report period does not match original PDF')
        period=year+'-12-31'
        candidate=top5(text,symbol=symbol,period=period,published=published,url=metadata['url'],document_bytes=document_bytes)
        # Publication now has stronger original-PDF issuer/year checks. Values
        # still require their exact top-five line and explicit monetary unit;
        # conflicting labels remain an error, never automatically reconciled.
        raw.update(candidate['metrics']);raw['report_period']=period;raw['top5_evidence']=candidate['evidence']
    return raw


def collect(conn,number,symbol,start,end,*,download=None):
    from core import open_market_products as store
    if number not in PROFILES or store.resolve(symbol,'stock')['symbol']!=symbol:raise ValueError('Governed issuer event scope required')
    # This local catalog is a stated coverage boundary, not a claim of access to
    # a commercial supplier's complete event/relationship universe.
    from core.open_announcement_catalog import read
    # Actual change/prospectus dates can precede a later result announcement.
    # Search an explicit bounded 90-day announcement lag; never substitute the
    # later announcement day for the requested business date.
    lookup_end=min(datetime.now(timezone(timedelta(hours=8))).date(),date.fromisoformat(end)+timedelta(days=90)).isoformat() if number in {112,114} else end
    metadata,catalog_observed=read(conn,symbol,start,lookup_end,return_observed=True)
    if not math.isfinite(catalog_observed) or not -5<=time.time()-catalog_observed<=172800:raise store.ProductUnavailable('Authoritative announcement catalog expired')
    if download is None:
        from open_products.remaining_worker import public_get
        download=public_get
    from open_products.announcement_archive import extract as pdf_text
    previous={}
    try:
        for fact in store.latest_snapshot('issuer_event_'+str(number),symbol):
            if fact.get('method_version')==VERSION and fact.get('ts_code')==symbol and fact.get('document_sha256'):previous[fact['announcement_id']]=fact
    except store.ProductUnavailable:pass
    output=[];size=0;unsupported=0
    for item in metadata:
        row=dict(item)
        if not matches(number,row['title']):continue
        url=row.get('url') or ''
        if url.startswith('finalpage/'):url='https://static.cninfo.com.cn/'+url
        fact=previous.get(str(row['ann_id']))
        if not fact or fact.get('source_url')!=url or fact.get('observed_date')!=str(row['publish_date'])[:10] or fact.get('title')!=row['title']:
            raw=download(url);text=pdf_text(raw)
            try:fact=extract(number,{**row,'symbol':symbol,'url':url},text,raw)
            except LookupError:
                unsupported+=1;continue
        business_day=fact.get('changeDate') if number==114 else fact.get('announceDate') if number==112 else fact['observed_date']
        if not start<=business_day<=end:continue
        size+=len(json.dumps(fact,ensure_ascii=False).encode())
        if size>12000000:raise ValueError('Split issuer event window to keep publication bounded')
        output.append(fact)
    if unsupported and not output:raise store.ProductUnavailable('Matching issuer actions need further literal field review')
    snapshot=store.save_snapshot('issuer_event_'+str(number),symbol,start,end,output,provider='issuer')
    return {'snapshot_id':snapshot,'rows':len(output),'catalog_rows':len(metadata),'observed_at':catalog_observed,'valid_until':catalog_observed+172800}


def query(number,query):
    from core import open_market_products as store
    if number not in PROFILES:raise ValueError('Unknown fixed issuer product')
    request=EventRequest.model_validate(query);codes=request.stockCodes or [request.stockCode]
    start=request.beginDate.isoformat();end=(request.endDate or datetime.now(timezone(timedelta(hours=8))).date()).isoformat()
    output=[];size=0;symbols=[]
    for code in codes:
        master=store.resolve(code,'stock')
        symbols.append(master['symbol'])
        for raw in store.snapshot('issuer_event_'+str(number),master['symbol'],start,end):
            if raw.get('ts_code')!=master['symbol'] or raw.get('method_version')!=VERSION or not raw.get('document_sha256') or not raw.get('source_url'):raise store.ProductContractError('Issuer event provenance mismatch')
            business_day=raw.get('changeDate') if number==114 else raw.get('announceDate') if number==112 else raw['observed_date']
            if not business_day or not start<=business_day<=end:continue
            row={key:raw[value] for key,value in PROFILES[number][2].items() if value in raw}
            row.update(stockCode=master['code'],stockName=master['name'])
            size+=len(json.dumps(row,ensure_ascii=False).encode())
            if len(output)>=10000 or size>16000000:raise ValueError('Split issuer query window, never truncate')
            output.append((raw['observed_date'],raw['announcement_id'],row))
    output.sort(key=lambda item:(item[0],item[2]['stockCode'],item[1]));offset=(request.pageNum-1)*request.pageSize
    return {'source':'issuer_disclosure_events','product':number,'methodology':VERSION,'items':[x[2] for x in output[offset:offset+request.pageSize]],
            'total':len(output),'page':request.pageNum,'page_size':request.pageSize,'symbols':symbols,
            'coverage_start':start,'coverage_end':end}
