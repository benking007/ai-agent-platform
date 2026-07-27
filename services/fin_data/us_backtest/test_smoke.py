#!/usr/bin/env python3
"""美股牛熊回测模块冒烟测试"""
import sys, random, json
sys.path.insert(0, '.')
from us_backtest.regime import classify_regime
from us_backtest.backtest import run_backtest

# 生成1000天模拟数据
random.seed(123)
prices = [100.0]
for i in range(999):
    prices.append(prices[-1] * (1 + random.gauss(0.0003, 0.012)))

daily = [{'trade_date': f'2024{str(101+i).zfill(3)}'[:8], 'close': p, 'open': p, 'high': p*1.01, 'low': p*0.99} for i, p in enumerate(prices)]

# 测试regime
print('=== regime test ===')
r = classify_regime(daily)
print(f'periods: {len(r["regime_periods"])}')
print(f'current: {r["summary"]["current_regime"]}')
print(f'bull: {r["summary"]["bull_pct"]:.1f}% bear: {r["summary"]["bear_pct"]:.1f}% range: {r["summary"]["range_pct"]:.1f}%')
assert len(r['regime_periods']) > 0, 'regime should have periods'
assert r['summary']['current_regime'] in ('BULL','BEAR','RANGE')
assert 'daily' in r, 'regime result must contain daily labels'
print('regime PASSED')

# 测试backtest（传入 daily 标签数组而非 regime_periods）
print('\n=== backtest test ===')
bt = run_backtest(daily, r['daily'])
print(f'total_return: {bt["total_return"]:.1%}')
print(f'annual_return: {bt["annual_return"]:.1%}')
print(f'max_drawdown: {bt["max_drawdown"]:.1%}')
print(f'sharpe: {bt["sharpe"]:.2f}')
vb = bt['vs_buyhold']
print(f'buyhold_return: {bt["buyhold_total_return"]:.1%}')
print(f'return_alpha: {vb["return_alpha"]:.1%}')
assert bt['total_return'] > -0.99
assert bt['sharpe'] > -10
assert 'equity_curve' in bt
print('backtest PASSED')

print('\n=== ALL TESTS PASSED ===')
