"""Native remaining macro/text contracts, with explicit documented corrections."""
from copy import deepcopy
from datetime import date
import json
from pydantic import create_model,Field
from .catalog_source import reference_catalog
from .reference_models import compile_model,models
from .errors import APIError

NUMBERS={169,170,192,194,195,197,198,199,201,205,209,210,211,212,213,214,215,216,222}
REFERENCE={e['number']:e for e in reference_catalog()['operations'] if e['number'] in NUMBERS}
OPERATIONS=[]
OVERRIDES={}
ERRATA={222:{'operationalReview':'string','publishDate':'string date:公告发布日期','reportPeriodEnd':'string date:报告期末'},209:{'pubDate':'source observation trading date, not a provider publication timestamp'}}
NOTES={
 169:'正文为离线归档PDF抽取文本，contentLength按Unicode字符截取；不是摘要。',
 170:'本平台确定性中文字符n-gram TF稀疏向量余弦相似度；向量版本/语料水位固定，非外部供应商模型等价。',
 192:'城乡零售金额亿元，增长率百分数；当月与累计分开；1-2月合并公布不可造1月。',
 194:'官方固定投资分项累计增长率百分数；只开放实际披露分项。',
 195:'独立明确货物贸易人民币亿元口径，不以美元值替代；当期与累计分开。',
 197:'全国一般公共预算累计支出亿元、累计同比百分数，非政府性基金支出。',
 198:'开发投资累计金额亿元、官方可比口径同比%，不从历史绝对值重算官方同比。',
 199:'金融机构人民币信贷收支存量亿元；不得混入本外币/存款类机构范围。',
 201:'官方SAFE BPM6季度金融账户，美元计价，保留初步/正式修订；原参考代码说明损坏须以公布的逐码裁决为准。',
 205:'官方就业/社保：人数万人、收支亿元、调查失业率百分数；参保为期末存量，就业/收支为累计。',
 209:'经ETF身份核验的东方财富历史日主力净流入，源元换算万元；不把申赎份额变化冒充主动买卖。',
 210:'当前真实子集：中国沪深300代表指数的官方日PE TTM，不声称覆盖所有国家/未来PE。',
 211:'独立口径：外国及国际组织净买入美国长期国债Notes/Bonds，百万美元；不含Bills，不是全部证券总流入。',
 212:'BIS广义名义有效汇率，月均2020=100，来源标注BIS；此来源不得作为额外收费数据转售。',
 213:'公开SIA/WSTS数据实际为3个月移动平均，保留此口径，不伪装原始单月；未授权明细不返回。',
 214:'Bundesbank官方10年期预期实际收益率，名义收益率减匹配期限预期通胀；不得用现期CPI替代。',
 215:'EIA美国原油月度日均产量，千桶/日，不是月总桶数；实际观察期不冒充发布日期。',
 216:'EIA STEO发布版本及历史/预测区分，致密油百万桶/日；库存仅核准具体油种定义。',
 222:'契约勘误：operationalReview:string、publishDate:yyyy-MM-dd、reportPeriodEnd:报告期末日期。原文保留；内容是年报经营评述原文抽取。',
}
for number,entry in REFERENCE.items():
    schema=deepcopy(entry['responseSchema'])
    raw=schema['properties']['data'].get('items',schema['properties']['data'])
    if number==222:
        for key,description in [('operationalReview','经营述评正文'),('publishDate','公告发布日期yyyy-MM-dd'),('reportPeriodEnd','报告期末日期yyyy-MM-dd')]:
            raw['properties'][key]={'type':'string','description':description}
    request,_=models(entry)
    if number==222:request=create_model('OperatingReviewsCorrectedRequest',__base__=request,pageSize=(int,Field(default=5,ge=1,le=5)))
    if number==209:raw['properties']['pubDate']['description']='来源盘后统计交易日，独立日期口径；非渠道精确发布时间'
    row=compile_model('RemainingRow'+str(number),raw,response=True)
    response=compile_model('RemainingResponse'+str(number),schema,response=True)
    OPERATIONS.append(dict(id=entry['operationId'],name=entry['title'],path=entry['path'],method=entry['method'],upstream='findata',
        source_path=('/remaining-text/' if number in {169,170,222} else '/remaining-macro/')+str(number),
        mapper='remaining_'+str(number),request=request,row=row,response_model=response,
        paginated='totalCount' in schema['properties'],coverage='partial',description=NOTES[number]+' 固定源离线采集，本地修订/覆盖/内容校验；未采集范围50301，不在HTTP请求中取上游。'))
    if number==212:OPERATIONS[-1]['charge_policy']='no_additional_charge'


def example_for(op):
    if not op.mapper.startswith('remaining_'):return None
    number=int(op.mapper.split('_')[1]);value={}
    for key,field in op.request.model_fields.items():
        if key in {'indCodes','indicatorCodes','indexCodes'}:
            spec=REFERENCE[number]['requestSchema']['properties'][key];value[key]=[spec.get('items',{}).get('enum',['110349001'])[0]]
    value.update({169:{'announcementId':258473},170:{'query':'投资者关系'},209:{'fundCode':'510300'},210:{'marketName':'China'},213:{'indexCodes':['150011009']},214:{'indexCodes':['150011050']},222:{'stockCode':'600519','pageSize':5}}.get(number,{}))
    # Macro series have no symbol. The retail-sales test already uses this month.
    if 'beginDate' in op.request.model_fields and 'beginDate' not in value:
        value.update(beginDate='2026-01-05' if number==209 else '2026-09-01', endDate='2026-01-09' if number==209 else '2026-09-30')
    return {key:item for key,item in value.items() if key in op.request.model_fields}


def source_params(op,request):
    if not op.mapper.startswith('remaining_'):return None
    if getattr(request,'pageSize',1)>5 and op.mapper=='remaining_222':raise APIError(400,40001,'经营评述每页最多5条')
    if op.mapper=='remaining_209' and (getattr(request,'fundCode',None) is None)==(getattr(request,'fundCodes',None) is None):raise APIError(400,40001,'请仅提供一个基金选择器')
    return {'query_json':json.dumps(request.model_dump(mode='json',exclude_none=True),ensure_ascii=False,separators=(',',':'),sort_keys=True)}


def map_response(op,request,body):
    if not op.mapper.startswith('remaining_'):return None
    number=int(op.mapper.split('_')[1])
    try:
        expected='native_text_archive_v1' if number in {169,170,222} else 'native_supplementary_v1'
        if type(body.get('product')) is not int or body.get('product')!=number or body.get('source')!=expected:raise ValueError('source identity')
        if not isinstance(body.get('methods'),list) or not body['methods'] or not all(isinstance(value,str) and value for value in body['methods']):raise ValueError('source method absent')
        if not isinstance(body.get('items'),list):raise ValueError('source rows')
        rows=[op.row.model_validate(row).model_dump(mode='json',exclude_none=True) for row in body['items']]
        total=body['total'];page=getattr(request,'pageNum',1);size=getattr(request,'pageSize',100)
        if type(total) is not int or total<0 or type(body.get('page')) is not int or type(body.get('page_size')) is not int or body.get('page')!=page or body.get('page_size')!=size or len(rows)!=min(size,max(0,total-(page-1)*size)):raise ValueError('pagination')
        for row in rows:
            when=next((row.get(key) for key in ('endDt','endDate','pubDate','publishDate','date') if row.get(key)),None)
            if not when:raise ValueError('Observation/publication date absent')
            if number not in {169,170,209,210,222} and not any(row.get(key) is not None for key in ('indCode','indicatorCode','indexCode')):raise ValueError('Missing actual indicator identity')
            if number==210 and row.get('indexCode')!='000300.SH':raise ValueError('Unverified representative index')
            if number==222:date.fromisoformat(row['reportPeriodEnd'])
            if when:
                observed=date.fromisoformat(when)
                if getattr(request,'beginDate',None) and observed<date.fromisoformat(request.beginDate):raise ValueError('before query window')
                if getattr(request,'endDate',None) and observed>date.fromisoformat(request.endDate):raise ValueError('after query window')
            if number==209:
                selected=getattr(request,'fundCodes',None) or [getattr(request,'fundCode',None)]
                if row.get('fundCode') not in selected:raise ValueError('fund identity')
            if number==210 and row.get('marketName')!=request.marketName:raise ValueError('market identity')
            if number==222 and row.get('stockCode')!=request.stockCode.split('.')[0]:raise ValueError('stock identity')
            if number==169 and row.get('announcementId')!=request.announcementId:raise ValueError('announcement identity')
            if not any(row.get(key) is not None for key in ('dataVal','dataValue','mainNetInflowAmount','peTtm','content','chunk','operationalReview')):raise ValueError('missing actual observation')
            for selector,field in [('indCodes','indCode'),('indexCodes','indexCode'),('indicatorCodes','indicatorCode')]:
                values=getattr(request,selector,None)
                if number==216 and field=='indexCode':field='indicatorCode'
                if values and str(row.get(field)) not in {str(x) for x in values}:raise ValueError('indicator identity')
        output={'code':0,'message':'ok','data':rows}
        if op.paginated:output.update(totalCount=total,pageNum=page,pageSize=size)
        elif total!=len(rows):raise ValueError('unpaginated truncation')
        return op.response.model_validate(output).model_dump(mode='json',exclude_none=True)
    except (ValueError,KeyError,TypeError) as exc:raise APIError(503,50302,'官方数据或正文校验未通过') from exc


def project(mapper,row):return None
