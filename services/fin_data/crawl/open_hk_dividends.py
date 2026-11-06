"""Fixed public THS Hong Kong dividend table collector, offline only."""
import hashlib
import re
from datetime import date
from lxml import html

VERSION='ths-hk-implemented-cash-dividend-v1'


def parse(raw,symbol):
    if not re.fullmatch(r'[0-9]{5}\.HK',symbol) or not isinstance(raw,bytes) or len(raw)>2000000:raise ValueError('Invalid HK dividend document')
    text=raw.decode('utf-8',errors='strict');tree=html.fromstring(text)
    code=symbol[:5];short=str(int(code)).zfill(4)
    if not re.search(r'\bvar\s+stockcode\s*=\s*[\'\"]'+code+r'[\'\"]',text):raise ValueError('HK dividend document security mismatch')
    title=''.join(tree.xpath('//title/text()'))
    if '(HK'+short+')' not in title or '分红派息' not in title:raise ValueError('HK dividend page identity absent')
    tables=tree.xpath('//table')
    if len(tables)!=1:raise ValueError('Ambiguous HK dividend table')
    labels=''.join(tables[0].xpath('.//th//text()'))
    if any(label not in labels for label in ('公告日期','方案','除净日','派息日','过户日期起止日','类型','进度')):raise ValueError('HK dividend header changed')
    if any('下一页' in ''.join(node.itertext()) for node in tree.xpath('//a')):raise ValueError('HK dividend pagination needs explicit collection')
    records=[];digest=hashlib.sha256(raw).hexdigest()
    currency={'港元':'HKD','港币':'HKD','美元':'USD','人民币':'RMB','欧元':'EUR','英镑':'GBP','加元':'CAD','澳元':'AUD'}
    for tr in tables[0].xpath('.//tr[td]'):
        cells=[''.join(td.itertext()).strip() for td in tr.xpath('./th|./td')]
        if len(cells)!=9:raise ValueError('HK dividend column count changed')
        announce,plan,ex,pay,transfer_start,transfer_end,period,progress,_=cells
        if progress!='实施完成':continue
        if not any(unit in plan for unit in currency):continue
        match=re.fullmatch(r'每股\s*(\d+(?:\.\d+)?)\s*('+ '|'.join(currency)+')',plan)
        if not match:continue # Never infer a number from a complex rights/scrip plan.
        amount=float(match[1])
        if amount<=0:raise ValueError('Non-positive implemented HK cash dividend')
        row={'ts_code':symbol,'ann_date':date.fromisoformat(announce).isoformat(),
             'cash_original':amount,'currency':currency[match[2]],'report_type':period,
             'source_url':'https://basic.10jqka.com.cn/176/HK'+short+'/bonus.html',
             'document_sha256':digest,'method_version':VERSION}
        for private,value in [('ex_date',ex),('pay_date',pay),('transfer_start',transfer_start),('transfer_end',transfer_end)]:
            if value not in {'--','-',''}:row[private]=date.fromisoformat(value).isoformat()
        records.append(row)
    return records


def collect(symbol,start,end,*,client=None):
    from core import open_market_products as store
    import httpx
    if not re.fullmatch(r'[0-9]{5}\.HK',symbol):raise ValueError('Governed HK symbol required')
    short=str(int(symbol[:5])).zfill(4);url='https://basic.10jqka.com.cn/176/HK'+short+'/bonus.html'
    def download(http):
        with http.stream('GET',url,timeout=25,follow_redirects=False,headers={'User-Agent':'Mozilla/5.0'}) as response:
            response.raise_for_status();chunks=[];size=0
            for chunk in response.iter_bytes():
                size+=len(chunk)
                if size>2000000:raise ValueError('HK dividend page too large')
                chunks.append(chunk)
        return b''.join(chunks)
    if client is None:
        with httpx.Client(timeout=25,follow_redirects=False) as http:raw=download(http)
    else:raw=download(client)
    rows=parse(raw,symbol)
    return store.save_snapshot('hk_dividends',symbol,'1900-01-01',end,rows,provider='ths')
