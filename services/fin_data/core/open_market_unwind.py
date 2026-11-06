"""A disclosed, causal breakout/recovery experiment, not a provider replica.

Signal: close exceeds prior 20-session high and MA5 > MA20. One position at a
time. The decision is made after close and execution starts next session. Stop
8%, target 20%, maximum 21 holding sessions, forced exit at the 22nd open.
When both boundaries occur in one daily bar the stop executes first. A-share
T+1 prevents a same-day exit after purchase. No fees/slippage are assumed.
"""
from datetime import date,timedelta

VERSION='platform-recovery-breakout20-v1'


def simulate(bars):
    trades=[];active=None;pending=None
    for index,row in enumerate(bars):
        if pending:
            active={**pending,'buy_index':index,'stockPosition':1}
            pending=None
            if row['open']<active['stopLossPrice']:
                trades.append({**active,'stockPosition':0,'stopReason':1})
                active=None
            else:active.update(buyDate=row['trade_date'],buyPrice=row['open'])
        if active:
            # The first executable exit is T+2 (purchase day is T+1).
            elapsed=index-active['buy_index']
            price=None;reason=None
            if elapsed>=21:price=row['open'];reason=3
            elif elapsed>=1:
                if row['open']<active['stopLossPrice']:price=row['open'];reason=2
                elif row['low']<=active['stopLossPrice']:price=active['stopLossPrice'];reason=2
                elif row['open']>=active['takeProfitPrice']:price=row['open'];reason=4
                elif row['high']>=active['takeProfitPrice']:price=active['takeProfitPrice'];reason=4
            if price is not None:
                trades.append({**active,'sellDate':row['trade_date'],'sell_index':index,'sellPrice':price,
                               'returnSignal':price/active['buyPrice']-1,'stockPosition':0,'stopReason':reason})
                active=None
        # Signals never inspect tomorrow's open or later closes. Do not overlap
        # a pending/active position, and do not immediately re-enter an exit day.
        if active is None and index>=20 and not (trades and trades[-1].get('sell_index')==index):
            history=bars[index-20:index]
            if row['close']>max(r['high'] for r in history) and sum(r['close'] for r in bars[index-4:index+1])/5>sum(r['close'] for r in bars[index-19:index+1])/20:
                pending={'publishDate':row['trade_date'],'generationDate':row['trade_date'],
                         'buyPriceReference':row['close'],'takeProfitPrice':row['close']*1.2,
                         'stopLossPrice':row['close']*.92,'stockPosition':0}
    if active:trades.append(active)
    elif pending:trades.append(pending)
    return trades


def query(product,masters,start,end):
    from core import open_market_products as store
    output=[];warm=(date.fromisoformat(start)-timedelta(days=366)).isoformat() if product=='stock_unwind_details' else (date.fromisoformat(end)-timedelta(days=900)).isoformat()
    for master in masters:
        bars=store.adjusted_bars(master,'stock',warm,end,required_start=start if product=='stock_unwind_details' else end)
        if len(bars)<21:raise store.ProductUnavailable('Insufficient causal recovery warm-up')
        if product=='stock_unwind_statistics' and bars[20]['trade_date']>(date.fromisoformat(end)-timedelta(days=366)).isoformat():
            raise store.ProductUnavailable('Full one-year recovery statistics window unavailable')
        trades=simulate(bars)
        if product=='stock_unwind_details':
            for trade in trades:
                if not start<=trade['generationDate']<=end:continue
                output.append({**store.identity_row(master,'stock'),**{k:v for k,v in trade.items() if k not in {'buy_index','sell_index'}}})
        else:
            row={**store.identity_row(master,'stock'),'isSignalPeriod':int(any(t.get('stockPosition')==1 or ('buyDate' not in t and 'stopReason' not in t) for t in trades))}
            for label,days in [('3m',91),('6m',183),('1y',366)]:
                beginning=(date.fromisoformat(end)-timedelta(days=days)).isoformat()
                selected=[t for t in trades if beginning<=t['generationDate']<=end]
                closed=[t for t in selected if t.get('sellDate') and t.get('buyDate')]
                row['signalCount'+label]=len(selected)
                if closed:
                    row['winRate'+label]=sum(t['returnSignal']>0 for t in closed)/len(closed)
                    row['returnAvg'+label]=sum(t['returnSignal'] for t in closed)/len(closed)
                    # The public reference declares an integer day average.
                    row['holdingDaysAvg'+label]=int(sum(t['sell_index']-t['buy_index'] for t in closed)/len(closed)+.5)
            output.append(row)
    return output
