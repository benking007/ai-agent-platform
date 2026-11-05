"""Versioned, causal daily technical calculations from a fixed OHLCV series.

No forward filling or future observations. Missing warm-up produces no value,
not zero. Price inputs must already be on one consistent adjustment basis.
"""
from __future__ import annotations

import math
from statistics import pstdev

VERSION = 'daily-technical-v1'


def number(value):
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError('Boolean is not a market number')
    result = float(value)
    if not math.isfinite(result):
        raise ValueError('Non-finite market number')
    return result


def mean(values, n):
    window = values[-n:]
    return sum(window) / n if len(window) == n and all(v is not None for v in window) else None


def ema(values, n):
    """SMA seed at n observations; recursive EMA thereafter."""
    out = []
    previous = None
    for i, value in enumerate(values):
        if value is None:
            previous = None
        elif previous is None:
            previous = mean(values[max(0, i + 1 - n):i + 1], n)
        else:
            previous += 2 / (n + 1) * (value - previous)
        out.append(previous)
    return out


def rolling(values, n):
    return [mean(values[max(0, i + 1 - n):i + 1], n) for i in range(len(values))]


def ratio(a, b, scale=1):
    return a / b * scale if a is not None and b not in (None, 0) else None


def rsi(close, period):
    gains = [None] + [max(b - a, 0) for a, b in zip(close, close[1:])]
    losses = [None] + [max(a - b, 0) for a, b in zip(close, close[1:])]
    out, up, down = [], None, None
    for j in range(len(close)):
        if j < period:
            out.append(None)
            continue
        if up is None:
            up, down = mean(gains[j - period + 1:j + 1], period), mean(losses[j - period + 1:j + 1], period)
        else:
            up = (up * (period - 1) + gains[j]) / period
            down = (down * (period - 1) + losses[j]) / period
        out.append(50.0 if up + down == 0 else up / (up + down) * 100)
    return out


def calculate(bars):
    """Return one result per supplied bar; stable prefixes never change."""
    if len(bars) > 5000:
        raise ValueError('Technical window is bounded to 5000 observations')
    close = [number(row['close']) for row in bars]
    high = [number(row['high']) for row in bars]
    low = [number(row['low']) for row in bars]
    opened = [number(row['open']) for row in bars]
    vol = [number(row.get('vol')) for row in bars]
    for h, l, c, o in zip(high, low, close, opened):
        if None in (h, l, c, o) or min(h, l, c, o) <= 0 or h < max(c, o, l) or l > min(c, o, h):
            raise ValueError('Invalid OHLC ordering')
    mas = {n: rolling(close, n) for n in (3, 5, 6, 10, 12, 20, 24, 30, 50, 60, 120, 250)}
    e12, e26 = ema(close, 12), ema(close, 26)
    dif = [a - b if a is not None and b is not None else None for a, b in zip(e12, e26)]
    dea = ema(dif, 9)
    e3 = ema(ema(e12, 12), 12)
    trix = [None] + [ratio(b - a, a, 100) if a is not None and b is not None else None for a, b in zip(e3, e3[1:])]
    dma = [a - b if a is not None and b is not None else None for a, b in zip(mas[10], mas[50])]
    ama = rolling(dma, 10)
    trs, pdm, mdm = [], [], []
    for j, (h, l) in enumerate(zip(high, low)):
        trs.append(max(h - l, abs(h - close[j - 1]), abs(l - close[j - 1])) if j else h - l)
        up, down = (h - high[j - 1], low[j - 1] - l) if j else (0, 0)
        pdm.append(up if up > down and up > 0 else 0)
        mdm.append(down if down > up and down > 0 else 0)
    atr, sm_p, sm_m, dx, adx = [], None, None, [], []
    sm_tr = None
    for j in range(len(bars)):
        if j < 13:
            atr.append(None); dx.append(None); adx.append(None)
            continue
        if sm_tr is None:
            sm_tr, sm_p, sm_m = mean(trs[:j + 1], 14), mean(pdm[:j + 1], 14), mean(mdm[:j + 1], 14)
        else:
            sm_tr = (sm_tr * 13 + trs[j]) / 14
            sm_p = (sm_p * 13 + pdm[j]) / 14
            sm_m = (sm_m * 13 + mdm[j]) / 14
        atr.append(sm_tr)
        pdi, mdi = ratio(sm_p, sm_tr, 100), ratio(sm_m, sm_tr, 100)
        dx.append(ratio(abs(pdi - mdi), pdi + mdi, 100) if None not in (pdi, mdi) else None)
        previous = adx[-1] if adx else None
        adx.append((previous * 13 + dx[-1]) / 14 if previous is not None and dx[-1] is not None else mean(dx, 14))
    rsis = {n: rsi(close, n) for n in (5, 6, 14)}
    k, d, obv, pvt, wad = 50.0, 50.0, 0.0, 0.0, 0.0
    money_pos, money_neg, wvads, adtm_up, adtm_down, dkx_mid, results, adtms = [], [], [], [], [], [], [], []
    volume_complete = True
    for j, raw in enumerate(bars):
        c, h, l, o, v = close[j], high[j], low[j], opened[j], vol[j]
        row = {'date': str(raw['trade_date'])[:10]}
        for n in (5, 10, 20, 30, 60, 120, 250):
            row[f'ma{n}d'] = mas[n][j]
        row.update(expma12=e12[j], macdDiff=dif[j], macdDea=dea[j],
                   macd=(dif[j] - dea[j]) * 2 if None not in (dif[j], dea[j]) else None,
                   dma=dma[j], dmaDma=dma[j], dmaAma=ama[j], mtm=c - close[j - 12] if j >= 12 else None,
                   mtmMtm=c - close[j - 12] if j >= 12 else None, trix=trix[j], trixTrix=trix[j],
                   trixTrma=mean(trix[max(0, j - 8):j + 1], 9), priceOscillator=ratio((mas[5][j] or 0) - (mas[20][j] or 0), mas[20][j], 100) if mas[5][j] else None,
                   rateOfChange=ratio(c - close[j - 12], close[j - 12], 100) if j >= 12 else None,
                   atr=atr[j], atrTr=trs[j], dmiAdx=adx[j],
                   dmiAdxr=(adx[j] + adx[j - 14]) / 2 if j >= 14 and None not in (adx[j], adx[j - 14]) else None)
        # Reconstruct the same Wilder DMI state causally, without future data.
        if j >= 13:
            if j == 13: dmi_tr, dmi_p, dmi_m = mean(trs[:14], 14), mean(pdm[:14], 14), mean(mdm[:14], 14)
            else:
                dmi_tr, dmi_p, dmi_m = (dmi_tr * 13 + trs[j]) / 14, (dmi_p * 13 + pdm[j]) / 14, (dmi_m * 13 + mdm[j]) / 14
            row.update(dmiPdi=ratio(dmi_p, dmi_tr, 100), dmiMdi=ratio(dmi_m, dmi_tr, 100))
        row['macdBar'] = row['macd']
        bbi_parts = [mas[n][j] for n in (3, 6, 12, 24)]
        row['bbi'] = row['bbibollBbi'] = mean(bbi_parts, 4)
        if j >= 19:
            mid, deviation = mas[20][j], pstdev(close[j - 19:j + 1])
            row.update(bollMid=mid, bollUpper=mid + 2 * deviation, bollLower=mid - 2 * deviation)
        if j >= 10 and all(r.get('bbi') is not None for r in results[-10:]) and row['bbi'] is not None:
            deviation = pstdev([r['bbi'] for r in results[-10:]] + [row['bbi']])
            row.update(bbibollUpper=row['bbi'] + 3 * deviation, bbibollLower=row['bbi'] - 3 * deviation,
                       bbiBollUpper=row['bbi'] + 3 * deviation, bbiBollLower=row['bbi'] - 3 * deviation)
        if mas[10][j] is not None:
            row.update(envUpper=mas[10][j] * 1.06, envLower=mas[10][j] * .94)
        if j >= 8:
            upper, lower = max(high[j - 8:j + 1]), min(low[j - 8:j + 1])
            rsv = ratio(c - lower, upper - lower, 100)
            rsv = 50.0 if rsv is None else rsv
            k, d = k * 2 / 3 + rsv / 3, d * 2 / 3 + (k * 2 / 3 + rsv / 3) / 3
            row.update(kdjK=k, kdjD=d, kdjJ=3 * k - 2 * d)
        for n, values in rsis.items():row[f'rsi{n}d'] = values[j]
        for n, label in [(6, 'bias6d'), (12, 'bias'), (24, 'bias24d')]:
            row[label] = ratio(c - mas[n][j], mas[n][j], 100) if mas[n][j] is not None else None
        if j:
            if v is not None:
                obv += v if c > close[j - 1] else -v if c < close[j - 1] else 0
                pvt += (c / close[j - 1] - 1) * v
            wad += c - min(l, close[j - 1]) if c > close[j - 1] else c - max(h, close[j - 1]) if c < close[j - 1] else 0
        volume_complete = volume_complete and v is not None
        row.update(obv=obv if volume_complete else None, pvt=pvt if volume_complete else None, wad=wad)
        typical = (h + l + c) / 3
        previous_typical = (high[j - 1] + low[j - 1] + close[j - 1]) / 3 if j else typical
        money_pos.append(typical * v if v is not None and typical > previous_typical else 0 if v is not None else None)
        money_neg.append(typical * v if v is not None and typical < previous_typical else 0 if v is not None else None)
        if j >= 14 and all(x is not None for x in money_pos[-14:] + money_neg[-14:]):
            pos, neg = sum(money_pos[-14:]), sum(money_neg[-14:])
            row['mfi'] = 50 if pos + neg == 0 else pos / (pos + neg) * 100
        wvads.append(ratio(c - o, h - l) * v if v is not None and h != l else 0 if v is not None else None)
        if j >= 23 and None not in wvads[-24:]:row['wvad'] = sum(wvads[-24:])
        adtm_up.append(max(h - o, o - opened[j - 1]) if j and o > opened[j - 1] else 0)
        adtm_down.append(max(o - l, opened[j - 1] - o) if j and o < opened[j - 1] else 0)
        if j >= 22:
            up, down = sum(adtm_up[-23:]), sum(adtm_down[-23:])
            row['adtm'] = ratio(up - down, max(up, down)) if up != down else 0
        adtms.append(row.get('adtm'))
        row['adtmMa'] = mean(adtms, 8)
        dkx_mid.append((3 * c + l + o + h) / 6)
        if j >= 19:row['dkx'] = sum((20 - n) * dkx_mid[j - n] for n in range(20)) / 210
        if j >= 25:
            ar_up = sum(high[n] - opened[n] for n in range(j - 25, j + 1))
            ar_down = sum(opened[n] - low[n] for n in range(j - 25, j + 1))
            row['ar'] = ratio(ar_up, ar_down, 100)
            br_up = sum(max(high[n] - close[n - 1], 0) for n in range(max(1, j - 25), j + 1))
            br_down = sum(max(close[n - 1] - low[n], 0) for n in range(max(1, j - 25), j + 1))
            row['br'] = ratio(br_up, br_down, 100)
        if j >= 12:row['psy'] = sum(close[n] > close[n - 1] for n in range(j - 11, j + 1)) / 12 * 100
        if j >= 5 and None not in vol[j - 5:j + 1]:row['volumeRatio'] = ratio(v, mean(vol[j - 5:j], 5))
        results.append({key: value for key, value in row.items() if value is not None})
    return results
