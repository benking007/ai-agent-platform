"""Official issuer excerpts, preserving only proven original-contract fields."""
from copy import deepcopy
from datetime import date
import json,re
from .catalog_source import reference_catalog
from .contracts import matches_requested_symbol
from .financial_expansion import FinancialRequest
from .reference_models import compile_model
from .errors import APIError

FIELDS={63:'publishDate reportPeriodEnd supplierPurchaseRatio customerSalesRatio totalSupplierPurchase totalCustomerSales',95:'date violationAction',96:'publishDate eventContent source',98:'announceDate eventContent infoSource',
        109:'announceDate rightsRatio rightsPrice currencyCode recordDate rightsShares',112:'announceDate rightsSharesActual rightsProceeds',114:'changeDate sharesTotal',108:'announceDate transactionIntro',117:'announceDate remark',120:'planChangeDescription',121:'latestPublishDate eventContent source'}
REFERENCE={row['number']:row for row in reference_catalog()['operations'] if row['number'] in FIELDS}
OPERATIONS=[];OVERRIDES={}
for number,entry in REFERENCE.items():
    schema=deepcopy(entry['responseSchema']);item=schema['properties']['data']['items']
    item['properties']={key:val for key,val in item['properties'].items() if key in set(FIELDS[number].split())|{'stockCode','stockName'}}
    row=compile_model('IssuerDisclosureRow'+str(number),item,response=True)
    response=compile_model('IssuerDisclosureResponse'+str(number),schema,response=True)
    OPERATIONS.append(dict(id=entry['operationId'],name=entry['title'],path=entry['path'],method=entry['method'],upstream='findata',
       source_path='/market-events/'+str(number),mapper='issuer_event_'+str(number),request=FinancialRequest,row=row,
       response_model=response,paginated=True,coverage='partial',
       description='issuer-official-disclosure-excerpt-v1：从治理本地公告目录中的交易所/巨潮原始PDF离线提取，每条为一份真实披露。日期筛选按该公告实际发布日期，正文为原文前12000字摘录；不是供应商标准化事件全集，不把更新公告当首次披露。未证实的金额、法律结论、角色关系不推断，累计诉讼公告不伪装已拆分的单个案件。'))
    if number in {109,112,114}:OPERATIONS[-1]['description']='原始发行人公告的逐字数字事实：109每股配股比例由每N股配M股相除、人民币每股价与计划股数；112只取实际有效认购股数/总额、日期为结果原文明确引用的配股说明书公告日，绝不以结果公告日代替；114仅已完成注销的原文总股本和明确实际办理完成日，不把每日股本观测日或公告日当变动日。112/114查询实际业务日期，离线检索最多90日后续公告（截至实际采集日），未证明的股份细类、承销或大股东数量省略。'
    if number==63:OPERATIONS[-1]['description']='原始发行人年度报告前五大客户/供应商披露，逐证券头、报告年度、官方公告日与原PDF SHA核验。只接受明确标签与单位的数字行；元转万元，百分比保留%，冲突行拒绝。日期查询按真实公告日，不把披露年猜成报告年，不把应收账款前五名误当销售客户，未披露值省略。'


def source_params(op,request):
    if not op.mapper.startswith('issuer_event_'):return None
    return {'query_json':json.dumps(request.model_dump(mode='json',exclude_none=True),ensure_ascii=False,separators=(',',':'))}


def map_response(op,request,body):
    if not op.mapper.startswith('issuer_event_'):return None
    number=int(op.mapper.rsplit('_',1)[1])
    try:
        page,size=request.pageNum,request.pageSize;total=body['total'];raw=body['items']
        if body.get('source')!='issuer_disclosure_events' or type(body.get('product')) is not int or body['product']!=number or body.get('methodology')!='issuer-official-disclosure-excerpt-v1':raise ValueError('Unknown issuer evidence source')
        if type(total) is not int or total<0 or type(body.get('page')) is not int or body.get('page')!=page or type(body.get('page_size')) is not int or body.get('page_size')!=size or not isinstance(raw,list) or len(raw)!=min(size,max(0,total-(page-1)*size)):raise ValueError('Unverified issuer pagination')
        codes=request.stockCodes or [request.stockCode];rows=[]
        symbols=body.get('symbols')
        if not isinstance(symbols,list) or any(not isinstance(symbol,str) or not re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)',symbol) for symbol in symbols) or len(symbols)!=len(codes) or len(set(symbols))!=len(symbols) or any(not matches_requested_symbol(symbol,codes) for symbol in symbols):raise ValueError('Unverified full issuer role set')
        selected={sym.split('.')[0] for sym in symbols}
        end=request.endDate or request._as_of
        if body.get('coverage_start')!=request.beginDate.isoformat() or body.get('coverage_end')!=end.isoformat():raise ValueError('Issuer query window attestation differs')
        for item in raw:
            if item.get('stockCode') not in selected or not any(item.get(key) is not None for key in FIELDS[number].split() if key not in {'date','publishDate','announceDate','latestPublishDate','source','infoSource','reportPeriodEnd'}):raise ValueError('Issuer role/fact absent')
            when=next((item.get(key) for key in ('changeDate','date','publishDate','announceDate','latestPublishDate') if item.get(key)),None)
            if when and not request.beginDate<=date.fromisoformat(when)<=end:raise ValueError('Issuer publication outside query')
            rows.append(op.row.model_validate(item).model_dump(mode='json',exclude_none=True))
        return dict(code=0,message='ok',data=rows,pageNum=page,pageSize=size,totalCount=total)
    except (ValueError,TypeError,KeyError,AttributeError) as exc:raise APIError(503,50302,'公告披露来源或字段未通过核验') from exc


def example_for(op):
    if not op.mapper.startswith('issuer_event_'):return None
    return {'stockCode':'600570.SH','beginDate':'2026-01-01','endDate':'2026-11-05','pageNum':1,'pageSize':10}
