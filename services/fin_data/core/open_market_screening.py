"""Versioned transparent daily screens, materialized offline for a traded universe.

The recipes are disclosed platform methods, not replicas of a closed supplier's
scores. Public queries never recompute all equities on an HTTP/event-loop path.
"""
from datetime import date,timedelta

from core import open_market_products as store
from core.open_market_technical import calculate,mean

VERSION='platform-daily-screen-v1'
CYCLES={1:(5,10,20),2:(10,20,60),3:(20,60,120)}
DATASETS={'screen_trend','screen_pattern','screen_volume'}


def describe(master,bars):
    if len(bars)<21:return {product:[] for product in DATASETS}
    metrics=calculate(bars);last=bars[-1];previous=bars[-2];now=metrics[-1];before=metrics[-2]
    output={product:[] for product in DATASETS};pct=(last['close']/previous['close']-1)*100
    identity={'stockCode':master['code'],'stockName':master['name'],'tradeDate':last['trade_date']}
    for cycle,(short,middle,long) in CYCLES.items():
        if len(bars)<long+1:continue
        prior=bars[-long-1:-1];highest=max(row['high'] for row in prior);lowest=min(row['low'] for row in prior)
        means=[mean([row['close'] for row in bars[-n:]],n) for n in (short,middle,long)]
        signals=[]
        if means[0]>means[1]>means[2]:signals.append('1')
        ma=means[1];previous_ma=mean([row['close'] for row in bars[-middle-1:-1]],middle)
        if last['close']>ma and previous['close']<=previous_ma:signals.append('2')
        if last['close']>highest:signals.append('3')
        if last['low']<=ma*1.01 and last['close']>=ma and last['close']>=last['open']:signals.append('4')
        if len(bars)>=long*2:
            old=bars[-2*long:-long]
            if max(row['high'] for row in bars[-long:])>max(row['high'] for row in old) and min(row['low'] for row in bars[-long:])>min(row['low'] for row in old):signals.append('5')
        previous_short=mean([row['close'] for row in bars[-short-1:-1]],short)
        if means[0]>means[1] and previous_short<=previous_ma:signals.append('6')
        output['screen_trend'].append({**identity,'cycleType':cycle,'trendScore':round(len(signals)/6*100,8),'matchedSignalCodes':','.join(signals)})
        if last['close']>highest or last['close']<lowest:
            output['screen_pattern'].append({**identity,'cycleType':cycle,'patternCode':5 if last['close']>highest else 6,'necklinePrice':highest if last['close']>highest else lowest,'upperBoundary':highest,'lowerBoundary':lowest,'statusCode':2})
        volumes=[row.get('vol') for row in bars]
        if last.get('vol') is None:continue
        prior_mean=mean(volumes[-long-1:-1],long)
        if prior_mean is None or prior_mean<=0:continue
        ratio=last['vol']/prior_mean;volume_signals=[]
        if ratio>=2 and last['close']>highest:volume_signals.append('1')
        if ratio<=.7 and last['low']<=ma*1.01 and last['close']>=ma:volume_signals.append('2')
        if ratio>=2 and abs(pct)<1:volume_signals.append('3')
        if ratio>=1.5 and last['close']<lowest:volume_signals.append('4')
        feedback='strong_positive' if pct>=3 else 'positive' if pct>.5 else 'strong_negative' if pct<=-3 else 'negative' if pct<-.5 else 'flat'
        volume={**identity,'cycleType':cycle,'volume':round(last['vol']*100),'priceFeedback':feedback,'volumePriceScore':max(0,min(100,50+25*(len(set(volume_signals)&{'1','2'})-len(set(volume_signals)&{'3','4'})))),'matchedSignalCodes':','.join(volume_signals)}
        if last.get('amount') is not None:volume['amount']=last['amount']*1000
        for days in (5,10,20,60):
            average=mean(volumes[-days:],days)
            if average is not None:volume['volumeMa'+str(days)]=round(average*100)
        output['screen_volume'].append(volume)
    return output


def build(day):
    day=store.iso(day);universe=store.market_day(day)
    warm=(date.fromisoformat(day)-timedelta(days=800)).isoformat()
    snapshots={product:[] for product in DATASETS}
    # The complete traded-day scope is attested by official market snapshots.
    # Missing canonical/history source aborts the whole build. Newly listed
    # instruments with insufficient observed history are explicit eligible=False.
    for symbol,fact in sorted(universe.items()):
        master=fact['master'];bars=store.adjusted_bars(master,'stock',warm,day,required_start=day)
        if bars[-1]['trade_date']!=day:raise store.ProductUnavailable('Screening universe observation missing')
        computed=describe(master,bars)
        for product,items in computed.items():
            snapshots[product].append({'ts_code':symbol,'trade_date':day,'methodology':VERSION,'eligible':bool(items),'items':items})
    # No product manifest is published before all securities finish. Per-product
    # immutable snapshots make re-runs idempotent from the reader's perspective.
    return {product:store.save_snapshot(product,'*',day,day,rows) for product,rows in snapshots.items()}


def match(actual,wanted,mode):
    actual=set(actual.split(',')) if actual else set();wanted=set(wanted or [])
    return not wanted or (wanted<=actual if str(mode)=='1' else bool(actual&wanted))


def query(product,day,filters):
    if product not in DATASETS:raise ValueError('Unknown screening product')
    try:
        rows=store.snapshot(product,'*',day,day)
    except store.ProductUnavailable:
        rows=[]
        warm=(date.fromisoformat(day)-timedelta(days=800)).isoformat()
        try:
            roles=store.governed_market()
        except store.ProductUnavailable:
            roles={}
        for symbol,master in sorted(roles.items()):
            try:
                bars=store.adjusted_bars(master,'stock',warm,day,required_start=day)
            except store.ProductUnavailable:
                continue
            if not bars or bars[-1]['trade_date']!=day:continue
            computed=describe(master,bars)
            rows.append({'ts_code':symbol,'trade_date':day,'methodology':VERSION,'eligible':bool(computed[product]),'items':computed[product]})
        if not rows:raise
    output=[];seen=set()
    for raw in rows:
        symbol=raw.get('ts_code')
        if symbol in seen or raw.get('trade_date')!=day or raw.get('methodology')!=VERSION:raise store.ProductUnavailable('Screening scope/methodology mismatch')
        seen.add(symbol)
        for row in raw['items']:
            if row['cycleType']!=filters.get('cycleType',1):continue
            if product=='screen_trend':
                if row['trendScore']<float(filters.get('minTrendScore',0)) or not match(row['matchedSignalCodes'],filters.get('signalCodes'),filters.get('matchMode',1)):continue
            if product=='screen_pattern':
                if filters.get('patternCodes') and str(row['patternCode']) not in filters['patternCodes']:continue
                if filters.get('statusCodes') and str(row['statusCode']) not in filters['statusCodes']:continue
            if product=='screen_volume':
                if row['volumePriceScore']<filters.get('minVolumePriceScore',0):continue
                if filters.get('priceFeedbacks') and row['priceFeedback'] not in filters['priceFeedbacks']:continue
                if not match(row['matchedSignalCodes'],filters.get('signalCodes'),filters.get('matchMode',1)):continue
            output.append(row)
    return output
