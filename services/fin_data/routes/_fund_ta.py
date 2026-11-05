"""Pure, deterministic daily-fund indicators (fund-ta-v1, no provider calls)."""
from __future__ import annotations

import math

VERSION = "fund-ta-v1"


def _mean(values, size):
    return [sum(values[i-size+1:i+1])/size if i >= size-1 and
            all(v is not None for v in values[i-size+1:i+1]) else None for i in range(len(values))]


def _ema(values, size, *, wilder=False):
    alpha = 1/size if wilder else 2/(size+1)
    result, previous, seed = [], None, []
    for value in values:
        if value is None:
            result.append(None)
            continue
        if previous is None:
            seed.append(value)
            if len(seed) < size:
                result.append(None)
                continue
            previous = sum(seed)/size
        else:
            previous += alpha*(value-previous)
        result.append(previous)
    return result


def _ratio(top, bottom, *, neutral=None, scale=1):
    return top/bottom*scale if bottom else neutral


def calculate(rows):
    """Return one indicator dict per sorted OHLCV row, with explicit warmups.

    Prices must be positive and complete. Volume is shares. RSI/DMI/ATR use
    Wilder smoothing; MACD is 12/26/9 with a doubled histogram. Indicators are
    calculated from the input bars, so callers decide the adjustment policy.
    """
    if not rows:
        return []
    data = {key: [] for key in ("open", "high", "low", "close", "volume")}
    for row in rows:
        for key in data:
            value = row[key]
            if isinstance(value, bool) or not math.isfinite(float(value)) or float(value) < (0 if key == "volume" else 1e-300):
                raise ValueError("Invalid fund OHLCV")
            data[key].append(float(value))
        if row["high"] < max(row["open"], row["close"], row["low"]) or row["low"] > min(row["open"], row["close"]):
            raise ValueError("Inconsistent fund OHLC")
    op, high, low, close, vol = (data[key] for key in ("open", "high", "low", "close", "volume"))
    length = len(rows)
    result = [{} for _ in rows]
    moving = {size: _mean(close, size) for size in (3, 5, 6, 10, 12, 20, 24, 50, 60, 120, 250)}
    for size in (5, 10, 20, 60, 120, 250):
        for i in range(length):
            result[i][f"ma{size}d"] = moving[size][i]
    fast, slow = _ema(close, 12), _ema(close, 26)
    diff = [a-b if a is not None and b is not None else None for a, b in zip(fast, slow)]
    signal = _ema(diff, 9)
    ema1 = _ema(close, 12)
    ema3 = _ema(_ema(ema1, 12), 12)
    trix = [None if i == 0 or ema3[i] is None or ema3[i-1] is None else
            _ratio(ema3[i]-ema3[i-1], ema3[i-1], scale=100) for i in range(length)]
    trma = _mean(trix, 9)
    dma = [a-b if a is not None and b is not None else None for a, b in zip(moving[10], moving[50])]
    ama = _mean(dma, 10)
    true_range, plus_dm, minus_dm, gains, losses = [], [], [], [], []
    dtm, dbm, typical, positive_flow, negative_flow = [], [], [], [], []
    adtm = []
    for i in range(length):
        previous = close[i-1] if i else close[i]
        true_range.append(max(high[i]-low[i], abs(high[i]-previous), abs(low[i]-previous)))
        up = high[i]-high[i-1] if i else 0
        down = low[i-1]-low[i] if i else 0
        plus_dm.append(up if up > down and up > 0 else 0)
        minus_dm.append(down if down > up and down > 0 else 0)
        gains.append(max(close[i]-previous, 0) if i else None)
        losses.append(max(previous-close[i], 0) if i else None)
        dtm.append(max(high[i]-op[i], op[i]-op[i-1]) if i and op[i] > op[i-1] else 0)
        dbm.append(max(op[i]-low[i], op[i-1]-op[i]) if i and op[i] < op[i-1] else 0)
        typical.append((high[i]+low[i]+close[i])/3)
        positive_flow.append(typical[i]*vol[i] if i and typical[i] > typical[i-1] else 0)
        negative_flow.append(typical[i]*vol[i] if i and typical[i] < typical[i-1] else 0)
        if i >= 22:
            up_sum, down_sum = sum(dtm[i-22:i+1]), sum(dbm[i-22:i+1])
            adtm.append(_ratio(up_sum-down_sum, max(up_sum, down_sum), neutral=0))
        else:
            adtm.append(None)
    atr = _ema(true_range, 14, wilder=True)
    pdi, mdi = _ema(plus_dm, 14, wilder=True), _ema(minus_dm, 14, wilder=True)
    pdi = [_ratio(p, a, neutral=0, scale=100) if p is not None and a is not None else None for p, a in zip(pdi, atr)]
    mdi = [_ratio(m, a, neutral=0, scale=100) if m is not None and a is not None else None for m, a in zip(mdi, atr)]
    dx = [_ratio(abs(p-m), p+m, neutral=0, scale=100) if p is not None and m is not None else None for p, m in zip(pdi, mdi)]
    adx = _ema(dx, 14, wilder=True)
    rsi = {}
    for size in (5, 14):
        mean_gain, mean_loss = _ema(gains, size, wilder=True), _ema(losses, size, wilder=True)
        rsi[size] = [100*g/(g+l) if g+l else 50 if g == 0 else None
                     for g, l in zip(mean_gain, mean_loss) if g is not None and l is not None]
        rsi[size] = [None]*(length-len(rsi[size]))+rsi[size]
    ema_range = _ema([h-l for h, l in zip(high, low)], 10)
    bbi = [sum(moving[n][i] for n in (3, 6, 12, 24))/4 if i >= 23 else None for i in range(length)]
    k_value = d_value = 50.0
    obv = pvt = 0.0
    wvad, ar_num, ar_den, br_num, br_den, cr_num, cr_den = [], [], [], [], [], [], []
    for i in range(length):
        item = result[i]
        item.update(macdDiff=diff[i], macdDea=signal[i], macd=(2*(diff[i]-signal[i]) if signal[i] is not None else None),
                    dmaDma=dma[i], dmaAma=ama[i], mtmMtm=close[i]-close[i-12] if i >= 12 else None,
                    trixTrix=trix[i], trixTrma=trma[i], dmiPdi=pdi[i], dmiMdi=mdi[i], dmiAdx=adx[i],
                    dmiAdxr=(adx[i]+adx[i-14])/2 if i >= 14 and adx[i] is not None and adx[i-14] is not None else None,
                    atr=atr[i], rateOfChange=_ratio(close[i]-close[i-12], close[i-12], scale=100) if i >= 12 else None,
                    chaikinVolatility=_ratio(ema_range[i]-ema_range[i-10], ema_range[i-10], neutral=0, scale=100)
                    if i >= 10 and ema_range[i] is not None and ema_range[i-10] is not None else None,
                    adtm=adtm[i], rsi5d=rsi[5][i], rsi14d=rsi[14][i])
        for field, size in (("bias", 12), ("bias6d", 6), ("bias24d", 24)):
            item[field] = _ratio(close[i]-moving[size][i], moving[size][i], scale=100) if moving[size][i] is not None else None
        if i >= 8:
            floor, roof = min(low[i-8:i+1]), max(high[i-8:i+1])
            rsv = _ratio(close[i]-floor, roof-floor, neutral=50, scale=100)
            k_value += (rsv-k_value)/3
            d_value += (k_value-d_value)/3
            item.update(kdjK=k_value, kdjD=d_value, kdjJ=3*k_value-2*d_value)
        if i >= 19:
            mid = moving[20][i]
            std = math.sqrt(sum((v-mid)**2 for v in close[i-19:i+1])/20)
            item.update(bollMid=mid, bollUpper=mid+2*std, bollLower=mid-2*std,
                        envUpper=mid*1.06, envLower=mid*.94, pressure=max(high[i-19:i+1]), support=min(low[i-19:i+1]))
        if i >= 33:
            center = sum(bbi[i-10:i+1])/11
            std = math.sqrt(sum((v-center)**2 for v in bbi[i-10:i+1])/11)
            item.update(bbibollBbi=bbi[i], bbibollUpper=bbi[i]+6*std, bbibollLower=bbi[i]-6*std)
        if i >= 11:
            roof, floor, tp = max(high[i-11:i+1]), min(low[i-11:i+1]), typical[i]
            item.update(mikeWr=2*tp-floor, mikeMr=tp+roof-floor, mikeSr=2*roof-floor,
                        mikeWs=2*tp-roof, mikeMs=tp-roof+floor, mikeSs=2*floor-roof)
        if i >= 13:
            positive, negative = sum(positive_flow[i-13:i+1]), sum(negative_flow[i-13:i+1])
            item["mfi"] = 100*positive/(positive+negative) if positive+negative else 50
        if i:
            obv += (1 if close[i] > close[i-1] else -1 if close[i] < close[i-1] else 0)*vol[i]
            pvt += (close[i]/close[i-1]-1)*vol[i]
        item.update(obv=obv, pvt=pvt)
        wvad.append(_ratio((close[i]-op[i])*vol[i], high[i]-low[i], neutral=0))
        ar_num.append(high[i]-op[i]); ar_den.append(op[i]-low[i])
        previous = close[i-1] if i else close[i]
        previous_tp = typical[i-1] if i else typical[i]
        br_num.append(max(high[i]-previous, 0)); br_den.append(max(previous-low[i], 0))
        cr_num.append(max(high[i]-previous_tp, 0)); cr_den.append(max(previous_tp-low[i], 0))
        if i >= 23:
            item["wvad"] = sum(wvad[i-23:i+1])/10000
        if i >= 25:
            for field, top, bottom in (("ar", ar_num, ar_den), ("br", br_num, br_den), ("cr", cr_num, cr_den)):
                item[field] = _ratio(sum(top[i-25:i+1]), sum(bottom[i-25:i+1]), neutral=None, scale=100)
        if i >= 12:
            item["psy"] = sum(close[j] > close[j-1] for j in range(i-11, i+1))/12*100
    return [{key: value for key, value in row.items() if value is not None} for row in result]
