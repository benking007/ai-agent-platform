"""Native supplementary datasets with frozen identities and explicit methods."""
from copy import deepcopy
from datetime import date
import json

from .catalog_source import reference_catalog
from .reference_models import models, compile_model, request_schema
from .errors import APIError

# Each field is independently supported; omitted opaque IDs/ratings are not guessed.
FIELDS = {
  190: {'date','totalSocialFinStockBn'},
  191: set('date openRate closeRate weightedAvgRate weightedAvgRateBond dealCount volume'.split()),
  193: set('currencyCode date source exchangeRate'.split()),
  196: set('indName indCode endDt dataVal'.split()),
  200: set('indicatorName indicatorCode endDate dataValue'.split()),
  218: set('indicatorName indicatorCode endDate dataValue'.split()),
  219: set('indicatorName indicatorCode endDate dataValue'.split()),
  220: set('indicatorName indicatorCode endDate dataValue'.split()),
  221: set('stockCode stockName date infoSource question replyDate reply'.split()),
  276: set('stockCode stockName stockNameEn marketName listDate delistDate'.split()),
  277: set('industryCode industryName parentCode ancestorsCodes industrySystem industryLevel'.split()),
  281: set('stockOde stockName reportDateEnd productName productIncome productProfit'.split()),
  286: set('tradeDate futureCode klineStartTime klinePeriod openPrice highPrice lowPrice closePrice volumeLot amount openInterest futureName'.split()),
  287: set('reportType tradeDate exchangeCode futureCode futureName warehouseReceiptQuantity warehouseReceiptChange measureUnit'.split()),
  291: set('bondCode bondName bondFullName exchange listDate delistDate maturityYears bondTypeName'.split()),
  299: set('tradeDate spotCode currencyCode prevClose openPrice highPrice lowPrice lastPrice'.split()),
}
BUSINESS = {190:('totalSocialFinStockBn',),191:('openRate','closeRate','weightedAvgRate','weightedAvgRateBond'),
    193:('exchangeRate',),196:('dataVal',),200:('dataValue',),218:('dataValue',),219:('dataValue',),220:('dataValue',),
    221:('question',),276:('stockName',),277:('industryName',),281:('productIncome','productProfit'),
    286:('closePrice',),287:('warehouseReceiptQuantity',),291:('bondName',),299:('lastPrice',)}
REFERENCE = {entry['number']: entry for entry in reference_catalog()['operations']}
SOURCE_WARNINGS = {
  218: ['EIA原始单位百分数%，不除100。endDate为实际周观察日，不推断公布日。'],
  219: ['EIA库存原始单位千桶，不擅自改为桶/百万桶。商业原油不含SPR，汽油为总汽油；不猜公布日。'],
  220: ['EIA库欣WTI现货FOB，美元/桶；不以CL期货或其他CFD代替，不猜公布日。'],
  291: ['本期仅既有验证的可转债/可交换债基础子集，六位代码；不声称全债券覆盖。非整数年限不截断成整数。'],
  191: ['本期明确仅R001.IB隔夜全市场质押回购子集；rateType数字编码未核实而省略。成交amount万元转亿元字符串，利率保持百分数。'],
  190: ['独立正确口径：totalSocialFinStockBn为期末社融存量亿元，sf_month.stk_endval万亿元乘10000；date是统计月末。原文存量/同比说明错位且外部样本误返增量，本平台明确语义归位，不声称错误增量样本等价。源无官方同比，Yoy省略。'],
  193: ['本平台明确规范为每1单位外币对应人民币：100JPY/CNY除100；CNY/外币取倒数。对照供应商方向未验证；保留原始参照，不声称其未证实的等价语义。'],
  281: ['stockOde沿用原文拼写。毛利仅在主营收入减主营成本与披露主营利润一致时提供；未知产业链产品编码、披露日期及分母比例不填。'],
  286: ['Tushare分钟标记为结束时刻，本平台减周期生成klineStartTime；tradeDate由交易所期货日历映射夜盘。当前已验证1分钟；其他周期及日盘/夜盘聚合不冒充已支持。'],
  287: ['仅经过SHFE品种角色核验的仓库明细聚合；不混入INE保税铜或汇总别名，不将仓库名冒充地区。'],
  299: ['仅已验证FXCM现货金/银报价，USD/金衡盎司；不以期货价格冒充现货。COPPER和XBRUSD尚待独立现货源。'],
}
OPERATIONS = []
OVERRIDES = {}
for number, fields in FIELDS.items():
    entry = REFERENCE[number]
    schema = deepcopy(entry['responseSchema'])
    data = schema['properties']['data']
    raw = data.get('items', data)
    raw['properties'] = {key: value for key, value in raw['properties'].items() if key in fields}
    if number in {218,219,220}:
        raw['properties']['dataValue']['description']={218:'EIA原始单位：百分数（%）',219:'EIA原始单位：千桶（不是桶或百万桶）',220:'EIA库欣WTI现货FOB，美元/桶'}[number]
    if number == 190:
        raw['properties']['totalSocialFinStockBn']['description']='期末社会融资规模存量，亿元；sf_month官方万亿元乘10000。独立正确语义裁决，原始参照说明错位不改写（sf-stock-100m-cny-v1）'
        raw['properties']['date']['description']='统计月份期末日期，不是发布日期'
    if number == 193:
        raw['properties']['exchangeRate']['description'] = '每1单位currencyCode外币兑人民币CNY；100JPY报价除100，CNY/外币报价取倒数（cfets-per-unit-v1）'
        raw['properties']['source']['description'] = 'CFETS官方中间价，原始方向及单位在来源说明中明确保留'
    request, _ = models(entry)
    row = compile_model('SupplementaryRow'+str(number), raw, response=True)
    response = compile_model('SupplementaryResponse'+str(number), schema, response=True)
    OPERATIONS.append(dict(id=entry['operationId'], name=entry['title'], path=entry['path'], method=entry['method'],
        upstream='findata', source_path='/supplementary/'+str(number), mapper='supplementary_'+entry['id'],
        request=request, row=row, response_model=response,
        paginated='totalCount' in schema['properties'], coverage='partial',
        description='固定官方来源离线采集及本地索引事实/覆盖窗口；未采集窗口返回50301，不在请求中调用上游。'+
                    ' '.join(SOURCE_WARNINGS.get(number, []))))


def example_for(op):
    if not op.mapper.startswith('supplementary_'):
        return None
    number = int(op.mapper.removeprefix('supplementary_api-'))
    schema = request_schema(REFERENCE[number])
    result = {}
    for key in schema.get('required', []):
        kind = schema['properties'][key].get('type')
        result[key] = [] if kind == 'array' else 1 if kind == 'integer' else '示例'
    cases = {193: {'currencyCode': ['USD','JPY']}, 196: {'indCodes': ['150000075']},
             200: {'indicatorCodes': ['601180012']},
             218: {'indicatorCodes':['990900003']},219:{'indicatorCodes':['990900001']},220:{'indicatorCodes':['888000001']}, 221: {'stockCode':'002594'},
             276: {'stockCodes':['600519']}, 277: {'industryCode':'110000'},
             281: {'stockCodes':['600519']}, 286: {'futureCode':'CU2612.SHF','klinePeriod':1},
             287: {'futureCode':'CU'}, 291: {'bondCode':'110059'}, 299: {'spotCode':'XAUUSD'}}
    result.update(cases.get(number, {}))
    if 'beginDate' in schema['properties']:
        # 193's own test observes the 2026-11-05 CFETS print.
        result.update(beginDate='2026-11-04',endDate='2026-11-05')
    if number in {190,196}:
        result.update(beginDate='2026-09-01',endDate='2026-09-30')
    return result


def source_params(op, request):
    if not op.mapper.startswith('supplementary_'):
        return None
    return {'query_json': json.dumps(request.model_dump(mode='json', exclude_none=True), ensure_ascii=False,
                                     sort_keys=True, separators=(',',':'))}


def map_response(op, request, body):
    if not op.mapper.startswith('supplementary_'):
        return None
    number = int(op.mapper.removeprefix('supplementary_api-'))
    try:
        page,size = getattr(request,'pageNum',1),getattr(request,'pageSize',100)
        if body['source']!='native_supplementary_v1' or body['product']!=number or not isinstance(body['methods'],list) or not body['methods'] or not all(isinstance(x,str) and x for x in body['methods']):
            raise ValueError('source identity')
        total=body['total']
        if type(total) is not int or total<0 or type(body['page']) is not int or type(body['page_size']) is not int:
            raise ValueError('pagination types')
        if body['page']!=page or body['page_size']!=size or len(body['items'])!=min(size,max(0,total-(page-1)*size)):
            raise ValueError('incomplete page')
        rows=[op.row.model_validate(row).model_dump(mode='json',exclude_none=True) for row in body['items']]
        for row in rows:
            for single,multiple,field in [('stockCode','stockCodes','stockOde' if number==281 else 'stockCode'),
                    ('futureCode','futureCodes','futureCode'),('bondCode','bondCodes','bondCode')]:
                values=getattr(request,multiple,None) or ([getattr(request,single)] if getattr(request,single,None) else [])
                if values and row.get(field) not in values:
                    raise ValueError('security selector mismatch')
            for selector,field in [('currencyCode','currencyCode'),('indCodes','indCode'),('indicatorCodes','indicatorCode')]:
                values=getattr(request,selector,None)
                if values and str(row.get(field)) not in {str(x) for x in values}:
                    raise ValueError('indicator selector mismatch')
            if not any(row.get(field) is not None and not isinstance(row.get(field),bool) and
                       (not isinstance(row.get(field),str) or row[field].strip()) for field in BUSINESS[number]):
                raise ValueError('identity-only fact')
        result=dict(code=0,message='ok',data=rows)
        if op.paginated:
            result.update(pageNum=page,pageSize=size,totalCount=total)
        elif total!=len(rows):
            raise ValueError('incomplete unpaginated result')
        return op.response.model_validate(result).model_dump(mode='json',exclude_none=True)
    except (KeyError,TypeError,ValueError) as exc:
        raise APIError(503,50302,'补充数据产品事实或分页未通过校验') from exc


def project(mapper, row):
    return None
