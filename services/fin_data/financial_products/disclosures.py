"""Evidence-first issuer disclosure candidates; never an automatic publisher."""
from datetime import date
import hashlib
import math
import re
from urllib.parse import urlsplit

VERSION='issuer-top5-disclosure-candidate-v1'
PUBLISHERS={'cninfo.com.cn','sse.com.cn','szse.cn','bse.cn'}
LABELS={
 'supplierPurchaseRatio':r'前[五5](?:名|大)(?:供应商|供货商)(?:的)?(?:合计)?采购(?:金额|额)(?:占年度采购总额比例|占年度采购总额的比例|占年度采购金额的比例|占比)',
 'customerSalesRatio':r'前[五5](?:名|大)客户(?:的)?(?:合计)?销售(?:金额|额)(?:占年度销售总额比例|占年度销售总额的比例|占年度销售金额的比例|占比)',
 'totalSupplierPurchase':r'前[五5](?:名|大)(?:供应商|供货商)(?:的)?合计采购(?:金额|额)',
 'totalCustomerSales':r'前[五5](?:名|大)客户(?:的)?合计销售(?:金额|额)',
}


def extract(text,*,symbol,period,published,url,document_bytes):
    parsed=urlsplit(url)
    if parsed.scheme!='https' or parsed.username or parsed.password or not parsed.hostname or not any(parsed.hostname==h or parsed.hostname.endswith('.'+h) for h in PUBLISHERS):raise ValueError('Issuer filing must use an approved official HTTPS publisher')
    if not re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)',symbol):raise ValueError('Invalid governed symbol')
    if date.fromisoformat(published)<date.fromisoformat(period):raise ValueError('Publication precedes report period')
    if not re.search(r'(?<!\d)'+symbol[:6]+r'(?!\d)',text):raise ValueError('Document does not contain exact security code; manual identity review required')
    values={};evidence={}
    for line_number,line in enumerate(text.splitlines(),1):
        normalized=re.sub(r'\s+','',line)
        for field,label in LABELS.items():
            suffix=r'[:：]?([-+]?\d[\d,]*(?:\.\d+)?)%'
            if field.startswith('total'):
                # A unit must be explicit on the matched line; never infer a
                # table-wide unit after a PDF has lost its original geometry.
                suffix=r'(?:\((万元|元)\)|（(万元|元)）)?[:：]?([-+]?\d[\d,]*(?:\.\d+)?)(万元|元)?'
            match=re.search(label+suffix,normalized)
            if not match:continue
            if field.startswith('total'):
                unit=match.group(1) or match.group(2) or match.group(4)
                if unit is None:continue
                value=float(match.group(3).replace(',',''))/(10000 if unit=='元' else 1)
            else:value=float(match.group(1).replace(',',''))
            if not math.isfinite(value) or value<0 or (not field.startswith('total') and value>100):raise ValueError('Disclosure value outside its financial domain')
            if field in values and values[field]!=value:raise ValueError('Conflicting disclosure lines require manual review')
            values[field]=value;evidence[field]={'line':line_number,'quote':line.strip(),'unit':'10k_CNY' if field.startswith('total') else 'percent'}
    if not values:raise ValueError('No unambiguous top-five disclosure with explicit units found')
    return {'apiId':'api-063','status':'candidate_requires_review','method':VERSION,'symbol':symbol,
            'reportPeriodEnd':period,'publishDate':published,'sourceUrl':url,
            'documentSha256':hashlib.sha256(document_bytes).hexdigest(),'metrics':values,'evidence':evidence,
            'reviewChecklist':['Exact issuer identity and exchange match','Original PDF/table units checked','Same fiscal period, consolidated annual top-five scope','Source authorization and publication date verified'],
            'autoPublish':False}
