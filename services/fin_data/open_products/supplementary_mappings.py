"""Audited raw-to-public mappings; no opaque IDs or unsupported units are guessed."""
from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime, timedelta
from decimal import Decimal
import re

DR = {'601180012':('DR001','DR001存款类机构质押式回购加权利率'),
      '601180013':('DR007','DR007存款类机构质押式回购加权利率'),
      '601180014':('DR014','DR014存款类机构质押式回购加权利率'),
      '601180015':('DR021','DR021存款类机构质押式回购加权利率'),
      '601180016':('DR1M','DR1M存款类机构质押式回购加权利率')}
METALS = {'CU':'铜','AL':'铝','ZN':'锌','PB':'铅','NI':'镍','SN':'锡','AU':'黄金','AG':'白银','AO':'氧化铝'}


def number(value):
    if isinstance(value,bool):
        raise ValueError('Boolean is not a financial observation')
    number=Decimal(str(value))
    if not number.is_finite():
        raise ValueError('Nonfinite financial observation')
    return number


def day(value):
    text=str(value)
    if re.fullmatch(r'\d{8}',text):
        text=text[:4]+'-'+text[4:6]+'-'+text[6:]
    return date.fromisoformat(text[:10]).isoformat()


def record(key,values):
    return {'key':str(key),'data':{key:value for key,value in values.items() if value is not None}}


def social_flow(raw):
    result=[]
    for row in raw:
        month=str(row['month'])
        if not re.fullmatch(r'\d{6}',month):
            raise ValueError('Invalid source month')
        year,month_number=int(month[:4]),int(month[4:])
        end=date(year,month_number,monthrange(year,month_number)[1]).isoformat()
        result.append(record(end,dict(indName='社会融资规模增量',indCode=150000075,endDt=end,
                                      dataVal=float(number(row['inc_month'])))))
    return result


def social_stock(raw):
    """Correct independent stock semantics, official trillion CNY to 100m CNY."""
    result=[]
    for row in raw:
        month=str(row['month'])
        year,month_number=int(month[:4]),int(month[4:])
        end=date(year,month_number,monthrange(year,month_number)[1]).isoformat()
        result.append(record(end,dict(date=end,totalSocialFinStockBn=float(number(row['stk_endval'])*10000))))
    return result


def repo(raw, *, dr=False):
    result=[]
    for row in raw:
        code=str(row['ts_code'])
        if not code.endswith('.IB'):
            continue
        maturity=code[:-3]
        if not re.fullmatch(r'(?:DR|R)(?:\d{3}|[1-9][MY])',maturity):
            continue
        if row.get('repo_maturity')!=maturity:
            raise ValueError('Repo role mismatch')
        when=day(row['trade_date'])
        if dr:
            match=next(((code,(name,label)) for code,(name,label) in DR.items() if name==maturity),None)
            if match is None:
                continue
            code,(_,label)=match
            result.append(record(code+':'+when,dict(indicatorCode=int(code),indicatorName=label,endDate=when,
                                                    dataValue=float(number(row['weight'])))))
        else:
            if maturity!='R001':
                continue
            values={'date':when}
            for source,target in [('open','openRate'),('close','closeRate'),('weight','weightedAvgRate'),('weight_r','weightedAvgRateBond')]:
                if row.get(source) is not None:
                    values[target]=float(number(row[source]))
            if row.get('num') is not None:
                count=number(row['num'])
                if count!=int(count) or count<0:
                    raise ValueError('Invalid repo transaction count')
                values['dealCount']=int(count)
            if row.get('amount') is not None:
                values['volume']=format(number(row['amount'])/10000,'f')
            result.append(record(maturity+':'+when,values))
    return result


def cfets(payload):
    if str(payload.get('head',{}).get('rep_code'))!='200':
        raise ValueError('CFETS response failed')
    when=day(payload['data']['lastDate'])
    result=[]
    for row in payload['records']:
        foreign=row['foreignCName']
        if not re.fullmatch(r'[A-Z]{3}',foreign):
            raise ValueError('Unverified CFETS currency')
        pair=row['vrtEName'].strip()
        rate=number(row['price'])
        if rate<=0:
            raise ValueError('Invalid FX quote')
        if pair==foreign+'/CNY':
            normalized=rate
        elif pair=='100'+foreign+'/CNY':
            normalized=rate/100
        elif pair=='CNY/'+foreign:
            normalized=1/rate
        else:
            raise ValueError('Unknown official FX quotation direction')
        result.append(record(foreign+':'+when,dict(currencyCode=foreign,date=when,exchangeRate=float(normalized),
                       source='CFETS中间价，CNY/1'+foreign+'；原始'+pair)))
    return result


def consultations(raw, symbol):
    result=[]
    for row in raw:
        if str(row['ts_code']) not in (symbol,symbol.split('.')[0]):
            raise ValueError('Consultation security mismatch')
        if not isinstance(row.get('q'),str) or not row['q'].strip():
            raise ValueError('A real source question is required')
        when=day(row['trade_date'])
        result.append(record(symbol+':'+when+':'+row['q'],dict(stockCode=symbol.split('.')[0],stockName=row.get('name'),
            date=when,infoSource='深交所互动易' if symbol.endswith('.SZ') else '上交所e互动',question=row['q'],
            replyDate=day(row['pub_time']) if row.get('pub_time') else None,reply=row.get('a'))))
    return result


def securities(masters):
    names={'SH':'上海证券交易所','SZ':'深圳证券交易所','BJ':'北京证券交易所'}
    return [record(row['code'],dict(stockCode=row['code'],stockName=row['name'],stockNameEn=row.get('name_en'),
             marketName=names[row['market']],listDate=day(row['list_date']) if row.get('list_date') else None,
             delistDate=day(row['delist_date']) if row.get('delist_date') else None)) for row in masters]


def industries(raw):
    result=[]
    by_code={str(row['industry_code']):row for row in raw}
    for row in raw:
        if row.get('src')!='SW2014' or row.get('level') not in {'L1','L2','L3'}:
            raise ValueError('Only actual SW2014 classification is supported')
        code=str(row['industry_code']);parent=row.get('parent_code');ancestors=[];seen={code}
        cursor=parent
        while cursor and str(cursor) in by_code:
            cursor=str(cursor)
            if cursor in seen:
                raise ValueError('Industry parent cycle')
            seen.add(cursor);ancestors.append(cursor);cursor=by_code[cursor].get('parent_code')
        result.append(record(code,dict(industryCode=code,industryName=row['industry_name'],
            parentCode=str(parent) if parent and str(parent) in by_code else None,
            ancestorsCodes=','.join(reversed(ancestors)) if ancestors else None,
            industrySystem='SYWG2014',industryLevel=int(row['level'][1]))))
    return result


def main_products(raw, symbol):
    result=[]
    for row in raw:
        if row.get('ts_code')!=symbol or row.get('curr_type') not in {'CNY','RMB','人民币'}:
            raise ValueError('Product disclosure role/currency mismatch')
        if row.get('bz_item') in {'合计','总计','合计特别调整'}:
            continue
        period=day(row['end_date']);values={'stockOde':symbol.split('.')[0],'reportDateEnd':period,'productName':row['bz_item']}
        if row.get('bz_sales') is not None:
            values['productIncome']=float(number(row['bz_sales']))
        if row.get('bz_sales') is not None and row.get('bz_cost') is not None:
            gross=number(row['bz_sales'])-number(row['bz_cost'])
            if row.get('bz_profit') is not None and abs(gross-number(row['bz_profit']))>Decimal('.01'):
                raise ValueError('Reported segment profit has a different cost basis')
            values['productProfit']=float(gross)
        if 'productIncome' not in values and 'productProfit' not in values:
            raise ValueError('No actual product revenue or gross profit')
        result.append(record(symbol+':'+period+':'+row['bz_item'],values))
    return result


def minute_bars(raw, symbol, period, calendar):
    """End-stamped source bars, real natural start and exchange business day."""
    if period != 1:
        raise ValueError('Unsupported minute period')
    opened=sorted(day(row['cal_date']) for row in calendar if row.get('is_open') in (1,'1'))
    def business_day(stamp):
        natural=stamp.date().isoformat()
        if stamp.hour>=20:
            candidates=[day for day in opened if day>natural]
        elif stamp.hour<8:
            candidates=[day for day in opened if day>=natural]
        else:
            candidates=[day for day in opened if day==natural]
        if not candidates:
            raise ValueError('Verified futures business calendar is missing')
        return candidates[0]
    result=[]
    for row in raw:
        if row.get('ts_code')!=symbol:
            raise ValueError('Futures contract mismatch')
        end=datetime.fromisoformat(row['trade_time']);start=end-timedelta(minutes=period)
        values=dict(futureCode=symbol,tradeDate=business_day(end),klineStartTime=start.isoformat(sep=' '),klinePeriod=period)
        for source,target in [('open','openPrice'),('high','highPrice'),('low','lowPrice'),('close','closePrice'),
                              ('vol','volumeLot'),('amount','amount'),('oi','openInterest')]:
            values[target]=float(number(row[source]))
        if values['highPrice']<max(values['openPrice'],values['closePrice'],values['lowPrice']) or values['lowPrice']>min(values['openPrice'],values['closePrice']):
            raise ValueError('Invalid futures OHLC')
        if any(values[key]<0 for key in ['volumeLot','amount','openInterest']):
            raise ValueError('Invalid futures quantity')
        result.append(record(symbol+':'+str(period)+':'+row['trade_time'],values))
    return result


def warehouse_summary(raw, selected=None):
    """Actual SHFE metal warehouse receipts; exclude BC aliases and totals."""
    grouped={};seen=set()
    for row in raw:
        code=row['symbol']
        if code not in METALS or (selected and code!=selected) or row.get('fut_name')!=METALS[code]:
            continue
        if row.get('warehouse','').strip() in {'合计','总计','小计','上期所交割库'}:
            raise ValueError('Ambiguous subtotal must not be double-counted')
        identity=(day(row['trade_date']),code,row['warehouse'])
        if identity in seen:
            raise ValueError('Duplicate warehouse role')
        seen.add(identity)
        if not row.get('unit'):
            raise ValueError('Warehouse source unit is missing')
        key=(identity[0],code,row['unit'])
        current=grouped.setdefault(key,[Decimal(0),Decimal(0)])
        quantity,change=number(row['vol']),number(row['vol_chg'])
        if quantity<0:
            raise ValueError('Negative warehouse receipts')
        current[0]+=quantity;current[1]+=change
    return [record(':'.join(key),dict(reportType='dailySummary',tradeDate=key[0],exchangeCode='SHFE',futureCode=key[1],
                    futureName=METALS[key[1]],warehouseReceiptQuantity=float(values[0]),
                    warehouseReceiptChange=float(values[1]),measureUnit=key[2])) for key,values in sorted(grouped.items())]
