---
name: fin-data-cz-strategy
description: 查询 cz100 策略历史回测库（V1 基线 / V4 consensus overlay / V5 trend filter）+ 980080 指数真实成分股变更日志。当用户问 V5 持仓、某调仓日的持仓、风险开关状态、版本 KPI 对比、单股期间收益、α/Sharpe/Calmar、指数在编时长、某只股票的入选/退选史、任意日成分股快照等时使用。当前实盘版本 is_live=v5。底层为 fin-data MySQL 7 张 cz_strategy_* 表，查询通过 fin-data venv 直连 DB。
---

# fin-data-cz-strategy（cz100 策略历史回测）

## 策略背景（先读这里）

在回答"为什么 V5 这样设计"、"V1 → V5 演进逻辑"、"现在还有哪些未解决的风险"等问题前，先读：

- `/root/.claude/bgjobs/scripts/cz100/STRATEGY.md` — 2 页决策备忘录（定位 / 演进 / 风险三块）

各版本细节仍在 `cz100/v4/README.md`、`cz100/v5/README.md`、`v5_report.md`，作为底料。

## 何时使用

当用户提问涉及 cz100 增长 100 指数（980080）策略的：
- **持仓**："V5 最新组合是啥"、"2026-02-09 持仓 top 10"、"某只票哪期被持有过"
- **KPI**："V5 vs V4 跑赢多少"、"Sharpe / Calmar / 胜率"、"V1 baseline 多少"
- **风险开关**："2008-08 是 risk_off 吗"、"全部 risk_off 期列出来"
- **当前实盘**："is_live 哪个版本"、"V5 实盘到下次调仓还多久"
- **单股归因**："某股票在 V5 里贡献了多少"、"top 10 持仓贡献"

## 数据来源

7 张 MySQL 表（库 `fin-data` on 阿里云 RDS）：

| 表 | 行数 | 含义 |
|---|---:|---|
| `cz_strategy_versions` | 3 | V1/V4/V5 元信息 + KPI |
| `cz_strategy_period_returns` | 231 | 77 期 × 3 版本的 ret/nav |
| `cz_strategy_holdings` | 9161 | V4(5569) + V5(3592) **策略持仓** |
| `cz_strategy_risk_state` | 77 | V5 风险开关 + 诊断指标 |
| `cz_strategy_stock_returns` | 14727 | 单股期间收益（V1+V4+V5） |
| `cz_strategy_index_changes` | 5068 | **980080 指数官方成分股进出日志** |
| `cz_strategy_index_calendar` | 80 | 80 个调整日 + tier 标识（live/restated/simulated） |

完整字段说明见 `/root/workspace/ai-agent-platform/services/fin_data/docs/DATABASE.md` 第五节。

**关键语义陷阱**：
1. V5 holdings/stock_returns 仅在 49 个 risk_on 期写入；要查"任意日 V5 实盘持仓"需先 join `cz_strategy_risk_state` 判 state
2. 等权策略，每只权重 = 1/n_held；看 composite_rank 是池内排序，**不是权重**
3. 回测不含交易成本/滑点；持现金期不计货基利息
4. **`cz_strategy_holdings` ≠ `cz_strategy_index_changes` 重建的成分股**：前者是 V4/V5 策略筛选后的 100 只（含 consensus overlay 从池外挤进的），后者是 980080 指数本体的真实成分股变更
5. `cz_strategy_index_calendar.tier` 三档：`live`（9 期，2024-后官方实时）、`restated`（51 期，2014-2024 官方追溯）、`simulated`（20 期，2007-2014 反推）—— 早期成分股不一定准确

## 查询入口

直连 DB 通过 fin-data venv：

```bash
/root/workspace/ai-agent-platform/services/fin_data/.venv/bin/python -c "
import sys
sys.path.insert(0, '/root/workspace/ai-agent-platform/services/fin_data')
from db_connection import get_connection
conn = get_connection()
cur = conn.cursor()
cur.execute(...)  # SQL here
for r in cur.fetchall(): print(dict(r) if isinstance(r, dict) else r)
conn.close()
"
```

返回行是 `_Row` 对象，既支持 `r['col']` 也支持 `r[0]`。

## 高频查询模板

### Q1：当前实盘版本 KPI

```sql
SELECT version, description, final_nav, cagr, max_drawdown,
       alpha_vs_csi300, sharpe, calmar, win_rate, is_live, locked_at
FROM cz_strategy_versions
WHERE is_live = 1;
```

### Q2：三版 KPI 对比表

```sql
SELECT version, final_nav, cagr, max_drawdown, alpha_vs_csi300,
       sharpe, calmar, win_rate
FROM cz_strategy_versions ORDER BY version;
```

### Q3：V5 最新 / 某调仓日的实盘组合

```sql
-- 取最新 risk_on 调仓日（V5 实盘真实持仓窗口）
SELECT h.rb_date, rs.state, h.composite_rank, h.ts_code, h.name, h.g1, h.g2
FROM cz_strategy_holdings h
JOIN cz_strategy_risk_state rs ON h.rb_date = rs.rb_date
WHERE h.version = 'v5'
  AND h.rb_date = (SELECT MAX(rb_date) FROM cz_strategy_holdings WHERE version='v5')
ORDER BY h.composite_rank;
```

### Q4：某只股票哪期被持有

```sql
SELECT version, rb_date, composite_rank, name
FROM cz_strategy_holdings
WHERE ts_code = %s
ORDER BY rb_date, version;
```

### Q5：V5 风险开关历史 + 命中分析

```sql
-- 全部 risk_off 期 + 当期 V4 vs V5 收益对比
SELECT rb_date, csi_close, sma200, mom60d, ret_v4, ret_v5, diff
FROM cz_strategy_risk_state
WHERE state = 'risk_off'
ORDER BY rb_date;
```

### Q6：V5 vs V4 NAV 路径 + 滚动 alpha

```sql
SELECT a.rb_date,
       a.nav_strategy AS nav_v5, b.nav_strategy AS nav_v4,
       a.nav_strategy / b.nav_strategy AS rel_strength
FROM cz_strategy_period_returns a
JOIN cz_strategy_period_returns b USING (rb_date)
WHERE a.version='v5' AND b.version='v4'
ORDER BY a.rb_date;
```

### Q7：某调仓日的最大赢家 / 最大输家（V5）

```sql
SELECT ts_code, ret
FROM cz_strategy_stock_returns
WHERE version = 'v5' AND rb_date = %s
ORDER BY ret DESC LIMIT 5;       -- 最大赢家
-- 反向 ASC 最大输家
```

### Q8：某只股票在 V5 累计被命中多少次

```sql
SELECT COUNT(DISTINCT rb_date) AS n_hits, AVG(ret) AS avg_ret
FROM cz_strategy_stock_returns
WHERE version='v5' AND ts_code = %s;
```

### Q9：980080 指数在编最长 Top N（仍在编版）

> 重建逻辑：从 `cz_strategy_index_changes` 按时序累计 in/out，对每个 ts_code 算累计在编期数。**纯 SQL 表达不出，要 Python 拉数据后重建**。

```python
import sys
from collections import defaultdict
sys.path.insert(0, '/root/workspace/ai-agent-platform/services/fin_data')
from db_connection import get_connection
conn = get_connection()
cur = conn.cursor()
cur.execute("""
    SELECT change_date, ts_code, name, event
    FROM cz_strategy_index_changes
    ORDER BY change_date, ts_code
""")
events_by_date = defaultdict(list)
name_map = {}
for r in cur.fetchall():
    events_by_date[r['change_date']].append((r['ts_code'], r['event']))
    name_map[r['ts_code']] = r['name']

holdings = set()
period_count = defaultdict(int)
first_in = {}
for cd in sorted(events_by_date.keys()):
    for ts, ev in events_by_date[cd]:
        if ev == 'in':
            holdings.add(ts)
            first_in.setdefault(ts, cd)
        else:
            holdings.discard(ts)
    for ts in holdings:
        period_count[ts] += 1

# 仍在编 + 累计期数倒序
ranked = [(ts, n) for ts, n in
          sorted(period_count.items(), key=lambda x: -x[1])
          if ts in holdings][:10]
```

### Q10：任意日的成分股快照

```sql
-- 在 :as_of_date 时点的成分股集合 = 截至该日的累计 in 减累计 out
WITH events AS (
    SELECT ts_code, event,
           ROW_NUMBER() OVER (PARTITION BY ts_code ORDER BY change_date DESC) AS rn,
           change_date
    FROM cz_strategy_index_changes
    WHERE change_date <= %s
)
SELECT DISTINCT e.ts_code, c.name
FROM events e
JOIN cz_strategy_index_changes c ON c.ts_code = e.ts_code
WHERE e.rn = 1 AND e.event = 'in'
GROUP BY e.ts_code;
```

更稳的方案是在 Python 里 reconstruct（同 Q9 算法，停在 as_of_date）。

### Q11：某只股票的全部进出史

```sql
SELECT change_date, event, reason, name
FROM cz_strategy_index_changes
WHERE ts_code = %s
ORDER BY change_date;
```

返回类似 `('20140512', 'in', 'rule_in') ('20151109', 'out', 'rule_out') ...`，可看出该股的"入选-退出-再入选"完整轨迹。

### Q12：tier 标识 + 调整日历

```sql
SELECT rb_date, tier
FROM cz_strategy_index_calendar
ORDER BY rb_date;
```

`tier` 值含义：
- `live`（9 期，最近）：实时指数发布期，数据 100% 可信
- `restated`（51 期，2014-2024）：官方追溯快照，质量高
- `simulated`（20 期，2007-2014 早期）：用规则反推，**早期成分股不一定准确**，引用结论时需说明

## 重要约束 / 注意事项

1. **V5 持仓不直接代表"实盘买入清单"**——是 backtest 等权 100 只的假设。小仓位实盘需子采样 + 质量过滤（剔 ST/未盈利/停牌等），见相关讨论。
2. **回撤是 backtest 假设下的**：包含全部 100 只等权 + 季度换手成本 0；实盘会有跟踪误差与摩擦成本。
3. **下次调仓日**：当前最新 rb_date=2026-02-09，按季频 02/05/08/11 模式估计下一次约 2026-05-11。新一期的 risk_state 信号也要等到那天 CSI300 收盘后才能算出。
4. **重新导入数据**：源数据在 `/root/.claude/bgjobs/scripts/cz100/{cz100-backtest, v4, v5}/`，重导脚本 `cz100/v5/migrate/migrate_to_fin_data.py`（INSERT OR REPLACE 幂等）。

## 与其他 fin-data skill 的边界

- 走本 skill：cz100 历史回测 / V5 实盘相关
- 走 `fin-data-realtime-quotes`：当前实时报价（cz_strategy_* 不存实时价格）
- 走 `fin-data-paper-trade`：模拟盘策略实盘跟踪（cz_strategy_* 是历史回测，不是实盘）
- 走 `fin-data-industry-leaders`：行业龙头池（不同选股逻辑，与 cz100 互补）
