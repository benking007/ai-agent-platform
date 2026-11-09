"""Issuer, exchange weekly stocks and CFETS valuations: actual source facts only."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
import hashlib
import json
import re

from pydantic import Field, create_model
from . import supplementary_cache as cache
from .contracts import models

NUMBERS = {275, 288, 295, 298}
ENTRIES = {n: cache.reviewed.ENTRIES['api-' + str(n)] for n in NUMBERS}
PROFILES = {}
for _number, _entry in ENTRIES.items():
    _request, _response = models(_entry)
    if _number == 275:
        _request = create_model('IssuerInternalPage', __base__=_request,
            pageNum=(int, Field(default=1, ge=1, le=100000)), pageSize=(int, Field(default=100, ge=1, le=500)))
    from .contracts import compile_model
    PROFILES[_number] = {'request': _request, 'row': compile_model('TailRow' + str(_number),
        _entry['responseSchema']['properties']['data']['items'], response=True),
        'date': {288: 'tradeDate', 295: 'firstPublishDate', 298: 'publishDate'}.get(_number),
        'measures': {275: ('isBondIssuer',), 288: ('inventoryCwk',), 295: ('proposalDate',), 298: ('modifiedDuration',)}[_number]}
PROFILES[275]['string_filters'] = [('companyName', 'companyName', 'contains')]
PROFILES[288]['scope'] = ('future', 'futureCode', 'futureCodes')
PROFILES[295]['string_filters'] = [('stockCode', 'stockCode', 'exact'), ('cbCode', 'cbCode', 'exact')]
PROFILES[295]['scope'] = ('stock', 'stockCode', 'stockCodes')
PROFILES[298]['scope'] = ('bond', 'bondCode', 'bondCodes')
cache.register(PROFILES)


def iso(value):
    raw = str(value)
    return date.fromisoformat(raw[:10] if '-' in raw else raw[:4] + '-' + raw[4:6] + '-' + raw[6:8]).isoformat()


def number(value):
    if value in (None, '', '---', '--'):
        return None
    if isinstance(value, bool):
        raise ValueError('boolean financial value')
    result = Decimal(str(value).replace(',', ''))
    if not result.is_finite():
        raise ValueError('nonfinite financial value')
    return float(result)


INVENTORY = {'inventoryLwk': 'pre_total', 'warehouseReceiptLwk': 'pre_futures', 'inventoryCwk': 'cur_total',
    'warehouseReceiptCwk': 'cur_futures', 'inventoryChange': 'chg_total', 'warehouseReceiptChange': 'chg_futures',
    'capacityLwk': 'pre_capacity', 'capacityCwk': 'cur_capacity', 'capacityChange': 'chg_capacity'}


def weekly_inventory(rows):
    """Region-level sums: exclude supplied subtotals and never double-count warehouses."""
    groups, identities = defaultdict(list), set()
    for row in rows:
        if not re.fullmatch(r'[A-Z]{1,4}', str(row.get('ts_code', ''))) or row.get('exchange') not in {'SHFE', 'INE'}:
            raise ValueError('not an SHFE/INE product')
        region, warehouse = row.get('area'), str(row.get('warehouse') or '')
        identity = (row['ts_code'], row['trade_date'], region, warehouse, row.get('grade'))
        if identity in identities:
            raise ValueError('duplicate physical inventory record')
        identities.add(identity)
        if not region or warehouse in {'合计', '小计', '总计'} or warehouse.endswith('商品总计'):
            continue
        groups[(row['ts_code'], iso(row['trade_date']), row['exchange'], region)].append(row)
    result = []
    for (symbol, when, exchange, region), members in sorted(groups.items()):
        units = {row.get('unit') for row in members}
        if len(units) != 1 or next(iter(units)) not in {'吨', '千克', '公斤'}:
            raise ValueError('unverified or mixed warehouse units')
        output = dict(reportType='weeklyDetail', statType=1, tradeDate=when, futureCode=symbol,
                      futureName=members[0]['fut_name'], exchangeCode=exchange, regionName=region,
                      measureUnit=next(iter(units)))
        for field, source in INVENTORY.items():
            values = [number(row.get(source)) for row in members]
            if all(value is not None for value in values):
                output[field] = sum(Decimal(str(value)) for value in values)
                output[field] = float(output[field])
        for current, previous, delta in [('inventoryCwk', 'inventoryLwk', 'inventoryChange'),
                                         ('warehouseReceiptCwk', 'warehouseReceiptLwk', 'warehouseReceiptChange')]:
            if all(field in output for field in (current, previous, delta)) and abs(output[current] - output[previous] - output[delta]) > 0.000001:
                raise ValueError('weekly inventory reconciliation failed')
        result.append({'key': [symbol, when, region], 'data': output})
    if not result:
        raise ValueError('no real weekly warehouse details')
    return result


VALUATION = {'dirtyPrice': 'vfullPrice', 'cleanPrice': 'vnetPrice', 'yieldRate': 'vyield',
             'modifiedDuration': 'mdfdDrtn', 'convexity': 'vltnCnvxty', 'basisPointValue': 'bssPntVl',
             'spreadDuration': 'sprdDrtn', 'spreadConvexity': 'sprdCnvxty', 'rateDuration': 'rateDrtn',
             'rateConvexity': 'rateCnvxty'}


def valuations(body, expected_date, code=None):
    if str(body.get('head', {}).get('rep_code')) != '200' or not isinstance(body.get('records'), list):
        raise ValueError('CFETS valuation response unavailable')
    records = []
    seen = set()
    for item in body['records']:
        symbol, when = str(item['bondcode']), iso(item['showDate'])
        if code and symbol != code:
            continue  # public preview can ignore its bondCode selector
        if when != expected_date or not re.fullmatch(r'[0-9A-Za-z.]{6,24}', symbol):
            raise ValueError('valuation date/security mismatch')
        if symbol in seen:
            raise ValueError('duplicate bond valuation')
        seen.add(symbol)
        row = {'publishDate': when, 'bondCode': symbol, 'bondName': item['bondName'],
               'currencyCode': item['bondCcy'], 'bondType': item['bondTypeName'],
               'couponType': item['irfloatflag'], 'recommendation': item.get('rcmmndtnMsg')}
        row.update({field: value for field, raw in VALUATION.items() if (value := number(item.get(raw))) is not None})
        if row.get('modifiedDuration') is None or row.get('dirtyPrice') is None:
            if code is None:
                continue
            raise ValueError('missing actual bond risk/price measures')
        records.append({'key': [symbol, when], 'data': row})
    if not records:
        raise LookupError('bond is outside the verified public valuation universe')
    return records


def issuers(convertibles, companies, listing_status):
    """Prove issuer roles by exact issuer legal-name prefix, never just the underlying stock."""
    company_by_symbol = {row['ts_code']: row for row in companies if row.get('com_name')}
    result = {}
    for bond in convertibles:
        company = company_by_symbol.get(bond.get('stk_code'))
        if not company or bond.get('cb_type') not in {'CB', None}:
            continue
        name = company['com_name'].strip()
        # An exchangeable's underlying shareholder is not necessarily its issuer.
        if not str(bond.get('bond_full_name') or '').startswith(name) or '可转换' not in str(bond.get('bond_full_name')):
            continue
        status = listing_status.get(company['ts_code'])
        if status not in {'L', 'D', 'P'}:
            continue
        credit = str(company.get('com_id') or '').upper()
        alphabet = '0123456789ABCDEFGHJKLMNPQRTUWXY'
        if credit:
            weights = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)
            if len(credit) != 18 or any(char not in alphabet for char in credit) or alphabet[(31 - sum(alphabet.index(char) * weight for char, weight in zip(credit[:17], weights)) % 31) % 31] != credit[-1]:
                raise ValueError('invalid source unified social credit identifier')
        identity = 'invstbot:issuer:' + (credit or hashlib.sha256(name.encode()).hexdigest()[:24])
        row = {'companyId': identity, 'companyName': name, 'isBondIssuer': 1, 'isListed': int(status == 'L')}
        if credit:
            row['creditCode'] = credit
        result[identity] = {'key': identity, 'data': row}
    if not result:
        raise ValueError('no exactly verified listed convertible issuer')
    return list(result.values())


def proposal(announcement, text, master):
    """First board proposal only. Revised proposals and guessed issue lifecycle are excluded."""
    title = announcement['title']
    if not re.search(r'(?:债券|转债)预案(?:$|[（(])', title) or '可转' not in title or any(word in title for word in ('修订', '摘要', '英文', '提示性')):
        raise ValueError('not an initial convertible issuance proposal')
    if announcement['ts_code'] != master['symbol']:
        raise ValueError('proposal issuer identity mismatch')
    compact = re.sub(r'\s+', '', text)
    if not any(value and value in compact for value in (master['name'], master.get('legal_name'))):
        raise ValueError('proposal PDF company identity absent')
    amount = re.search(r'募集资金总额(?:为|不超过|不低于)?(?:人民币)?([0-9,]+(?:\.[0-9]+)?)(亿元|万元|元)', compact)
    row = {'stockCode': master['code'], 'stockName': master['name'], 'cbType': 1,
           'firstPublishDate': iso(announcement['ann_date']), 'proposalDate': iso(announcement['ann_date']),
           'processName': '发行预案公告'}
    if master.get('legal_name'):
        row['issuer'] = master['legal_name']
    if amount and '不低于' not in amount.group(0):
        row['plannedSizeMax'] = float(Decimal(amount.group(1).replace(',', '')) *
                                      {'亿元': Decimal(100), '万元': Decimal('.01'), '元': Decimal('.000001')}[amount.group(2)])
    return {'key': [master['symbol'], announcement.get('ann_id', announcement['url'])], 'data': row}


def read(conn, number, query):
    if number == 295 and query.get('cbCode'):
        raise LookupError('historical proposal-to-issued-security link has not been verified')
    if number == 295 and query.get('stockCode'):
        sc = str(query['stockCode'])
        field = 'symbol' if '.' in sc else 'code'
        masters = cache._rows(conn, "SELECT symbol,code,market FROM core_instruments WHERE "+field+"=%s AND instrument_type='equity' AND governance_flag='active' AND is_index=0 AND currency='CNY' AND market IN ('SH','SZ','BJ') LIMIT 2", (sc,))
        if len(masters) != 1:
            raise ValueError('One governed stock identity required for proposal query')
        query = {**query, 'stockCode': masters[0]['code']}
    if number != 275:
        return cache.read(conn, number, query)
    result = cache.read(conn, number, {**query, 'pageSize': 500})
    if result['total'] == 0:
        raise LookupError('issuer not in verified normal-convertible issuer subset')
    if result['total'] > 5000:
        raise ValueError('Narrow the company name selector')
    rows = result['items']
    for page in range(2, (result['total'] + 499) // 500 + 1):
        rows.extend(cache.read(conn, number, {**query, 'pageNum': page, 'pageSize': 500})['items'])
    return {**result, 'items': rows, 'page_size': max(100, len(rows))}
