"""Exact CFETS/SHFE facts and explicitly scoped issuer/proposal source products."""
from copy import deepcopy
from datetime import date
import json

from .catalog_source import reference_catalog
from .reference_models import models, compile_model
from .errors import APIError

NUMBERS = {275, 288, 295, 298}
ENTRIES = {e['number']: e for e in reference_catalog()['operations'] if e['number'] in NUMBERS}
NOTES = {
    275: '现提供经Tushare法定企业名与普通可转债发行主体精确交叉核验的上市发行人子集；统一社会信用代码使用官方com_id并校验校验位，企业ID使用invstbot:issuer命名空间。未核验的英文法定名称不返回；范围外不作无发债记录的断言。',
    288: '官方SHFE/INE库存周报：按原始仓库明细汇成地区行，排除重复合计；statType=1表示地区汇总，单位保留吨/千克。包含实际披露周，不把仓单日报当周报。',
    295: '原始CNINFO可转债初始预案PDF，支持按正股及首次公告区间；修订稿不冒充初次预案，不从发行公告推断董事会日期。已发行转债代码与历史预案关联未核验时返回50301。',
    298: 'CFETS中国货币网公开估值事实；净全价元/百元面值、收益率%、久期年、凸性年²、BPV元/百元/1bp。仅覆盖其可公开核验的债券/日期，不用指数久期冒充个券久期。',
}
OPERATIONS = []
for n, entry in ENTRIES.items():
    request, response = models(entry)
    raw = deepcopy(entry['responseSchema']['properties']['data']['items'])
    if n == 275:
        raw['properties'] = {k: v for k, v in raw['properties'].items() if k in {'companyId', 'creditCode', 'companyName', 'isBondIssuer', 'isListed'}}
    row = compile_model('PublicTailRow' + str(n), raw, response=True)
    OPERATIONS.append(dict(id=entry['operationId'], name=entry['title'], path=entry['path'], method=entry['method'],
        upstream='findata', source_path='/tail/' + str(n), mapper='tail_' + str(n), request=request, row=row,
        paginated='totalCount' in entry['responseSchema']['properties'], coverage='partial', description=NOTES[n]))


def example_for(op):
    if not op.mapper.startswith('tail_'):
        return None
    return {275: {'companyName': '浦东发展银行'}, 288: {'futureCode': 'CU', 'pageSize': 100},
            295: {'stockCode': '301132', 'beginDate': '2025-10-01', 'endDate': '2025-10-31'},
            298: {'bondCode': '020005', 'pageSize': 100}}[int(op.mapper[5:])]


def source_params(op, request):
    if not op.mapper.startswith('tail_'):
        return None
    values = request.model_dump(mode='json', exclude_none=True)
    for one, many in (('futureCode', 'futureCodes'), ('bondCode', 'bondCodes'), ('stockCode', 'cbCode')):
        if op.mapper in {'tail_288', 'tail_298', 'tail_295'} and one in type(request).model_fields:
            if (values.get(one) is None) == (values.get(many) is None):
                raise APIError(400, 40001, '请只提供一个证券或品种选择器')
    for key in ('futureCodes', 'bondCodes'):
        if values.get(key) and (len(values[key]) > 20 or len(set(values[key])) != len(values[key])):
            raise APIError(400, 40001, '批量代码最多20个且不能重复')
    if op.mapper == 'tail_295' and values.get('stockCode'):
        values['stockCode'] = values['stockCode'].split('.')[0]
    return {'query_json': json.dumps(values, ensure_ascii=False, separators=(',', ':'))}


def map_response(op, request, body):
    if not op.mapper.startswith('tail_'):
        return None
    n = int(op.mapper[5:])
    try:
        if body.get('source') != 'native_supplementary_v1' or body.get('product') != n or body.get('methods') != ['official-tail-v1']:
            raise ValueError('source identity')
        rows = [op.row.model_validate(row).model_dump(mode='json', exclude_none=True) for row in body['items']]
        total = body['total']
        page, size = getattr(request, 'pageNum', 1), getattr(request, 'pageSize', 100)
        if type(total) is not int or total < 0:
            raise ValueError('count')
        if op.paginated:
            if type(body['page']) is not int or type(body['page_size']) is not int or body['page'] != page or body['page_size'] != size or len(rows) != min(size, max(0, total - (page - 1) * size)):
                raise ValueError('pagination')
        elif len(rows) != total:
            raise ValueError('unpaginated truncation')
        for row in rows:
            if n in {288, 298}:
                key = 'futureCode' if n == 288 else 'bondCode'
                selection = getattr(request, key + 's', None) or [getattr(request, key, None)]
                if row[key] not in selection:
                    raise ValueError('source security mismatch')
            when = row.get({288: 'tradeDate', 295: 'firstPublishDate', 298: 'publishDate'}.get(n, ''))
            if when:
                date.fromisoformat(when)
                if getattr(request, 'beginDate', None) and when < request.beginDate or getattr(request, 'endDate', None) and when > request.endDate:
                    raise ValueError('out of requested date window')
            if n == 275 and request.companyName not in row['companyName']:
                raise ValueError('issuer name mismatch')
            if n == 295 and getattr(request, 'stockCode', None) and row['stockCode'] != request.stockCode.split('.')[0]:
                raise ValueError('proposal issuer mismatch')
        result = {'code': 0, 'message': 'ok', 'data': rows}
        if op.paginated:
            result.update(totalCount=total, pageNum=page, pageSize=size)
        return result
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise APIError(503, 50302, '金融数据身份或覆盖校验失败') from exc


def project(mapper, row):
    return None
