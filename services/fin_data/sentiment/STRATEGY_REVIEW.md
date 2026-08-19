# 五因子情绪模型策略审视报告

> 审视时间: 2026-07-28
> 审视人: 财富顾问小马 (Agim Agent)
> 触发: 创业板 -3.61% + 其他主要指数大跌行情下，模型输出"中性/持仓观望"

---

## 一、算法现状

### 1.1 五因子架构

| 因子 | 权重 | 数据源 | 实时性 |
|------|------|--------|--------|
| text_sentiment (社区情绪) | 25% | 东方财富股吧 + 基金吧 + 同花顺快讯 | 准实时 (15分钟) |
| fund_flow (资金面) | 20% | AKShare 北向资金 + 机构龙虎榜 | T+0 (延迟) |
| market_breadth (市场面) | 25% | AKShare 涨跌停 + 北向涨跌家数 + 腾讯指数行情 + K线 | T+0 |
| technical (技术面) | 15% | AKShare 沪深300 K线 (20日均线+动量+波动率) | T+0 |
| emotion_strength (情绪强度) | 15% | 选股通涨停池 + 情绪异动解读 | T+0 |

### 1.2 评分合成方式

纯线性加权求和，无非线性变换，无地板/天花板加速：

```
composite = Σ(factor_score × weight)
```

阈值区间:

| 区间 | 等级 | 操作建议 |
|------|------|----------|
| 0.00–0.15 | 极度恐慌 | 重仓买入 |
| 0.15–0.30 | 恐慌 | 分批买入 |
| 0.30–0.45 | 偏空 | 轻仓试探 |
| 0.45–0.55 | 中性 | 持仓观望 |
| 0.55–0.70 | 偏多 | 持股待涨 |
| 0.70–0.85 | 乐观 | 逐步减仓 |
| 0.85–1.00 | 极度乐观 | 减仓止盈 |

### 1.3 各因子内部算法

**社区情绪 (text_sentiment)**
- 子源权重: 股吧 40% / 基金吧 25% / 快讯 35%
- SnowNLP 情感分 + 金融词典调整 (每个正/负关键词 ±0.08)
- 无子源时返回 0.5 中性

**资金面 (fund_flow)**
- 北向资金: 阶梯阈值映射 (0 亿 → 0.60, -20亿 → 0.40, -50亿 → 0.20)
- 机构共识: 买入机构数/总机构数
- 两者 6:4 加权

**市场面 (market_breadth)** — 四个子因子均权 25%:
- 涨跌停比: `limit_up / (limit_up + limit_down + 1)`
- 涨跌家数比: `up_count / (up_count + down_count)`
- 指数涨跌幅映射: `score = 0.5 + avg_change_pct / 10`
- 成交额因子: 与近5日均量对比

**技术面 (technical)**
- MA偏离度: `0.5 + deviation_pct / 20`
- 5日动能: `0.5 + momentum_pct / 10`
- 波动率收敛: 高波动向 0.5 收敛
- 无K线数据 → 返回 0.5 (neutral)

**情绪强度 (emotion_strength)**
- 涨停池规模 (50%): 涨停数阶梯映射
- 连板高度 (25%): `min(1.0, 0.3 + max_streak × 0.1)`
- 题材集中度 (25%): 头部3题材占比映射

---

## 二、今日数据诊断 (2026-07-28 13:02)

### 2.1 各因子读数

| 因子 | 评分 | 贡献 (×weight) | 关键子项 |
|------|------|---------------|----------|
| text_sentiment | 0.4454 | 0.1113 | 快讯0.35/股吧0.53/基金0.45 |
| fund_flow | 0.5920 | 0.1184 | 北向0亿→0.60, 机构0.58 |
| market_breadth | 0.4703 | 0.1176 | 涨跌停比0.77, 涨跌比0.39, 指数变化0.22 |
| technical | 0.5000 | 0.0750 | **数据缺失，默认0.5** |
| emotion_strength | 0.7177 | 0.1077 | 涨停53只, 连板6板, 题材集中 |
| **综合** | **0.5300** | | **中性 / 持仓观望** |

### 2.2 矛盾点分析

**大跌行情 vs 模型输出 "中性" 的根本原因:**

1. **emotion_strength (0.7177) 强烈对冲下跌信号**: 
   涨停仍有53只、最高6连板、题材(光刻机/大消费)活跃。模型将「市场活跃度」等同于「乐观情绪」，在大跌中仍给出高分。该因子贡献了 +0.1077，而如果它反映真实恐慌，应为 0.2–0.3。

2. **market_breadth 子因子相互抵消**:
   - 涨跌停比 0.7681 (53涨停 vs 15跌停) → 偏多
   - 涨跌家数比 0.3919 (1330涨 vs 2064跌) → 偏空
   - 指数涨跌 0.2213 (平均 -2.79%) → 偏空
   - 综合后 0.4703，几乎中性

3. **指数涨跌幅映射过于温和**:
   映射公式 `0.5 + avg_change/10`：-5% → 0.0, -3% → 0.2, 0% → 0.5。
   且仅占 market_breadth 的 25%（占总分 6.25%），一个 -5% 暴跌对总分的影响仅 -0.031。

4. **北向资金映射偏多**:
   阶梯阈值 `(0, 0.60)` → 零净流入仍给 0.60（高于中性的 0.50），基础偏多。

5. **技术面数据缺失**:
   2026-07-28 13:02 的 technical 因K线数据不可用返回了 0.5。在大跌中，技术面本该反映负面信号（MA偏离、负动量），却以中性值参与计算。

6. **社区情绪反应滞后**:
   股吧评分 0.525（略偏多），快讯 0.349（偏空）。散户社区在大跌初期往往还在讨论"抄底"，情绪转向有滞后。

---

## 三、历史回测：模型从未触发恐慌

### 3.1 统计概况

- 总记录: 229条，覆盖12个交易日
- 等级分布: 中性 53.3% | 偏多 34.1% | 偏空 12.7%
- **恐慌 (< 0.30): 0次**
- **极度恐慌 (< 0.15): 0次**
- 历史最低分: 0.4072 (2026-07-21, 仍为"偏空")

### 3.2 压力测试：极端行情下的模型表现

| 日期 | 行情 | 模型评分 | 等级 | 问题 |
|------|------|----------|------|------|
| 07-18 | 上证-3.0% 深证-5.4% **创业板-7.2%** | 0.4353 | 偏空 | 历史性暴跌仅判"偏空" |
| 07-25 | 上证-1.6% 深证-2.5% 创业板-2.7%, 333涨/3169跌 | 0.4871 | **中性** | 9.5%上涨家数仍判中性 |
| 07-28 | 创业板-3.61%, 各大指数普跌 | 0.5300 | **中性** | 当前问题 |
| 07-14 | 上证-2.1% 深证-3.5% 创业板-3.1% | 0.4270 | 偏空 | 三指数大跌仅判偏空 |

**结论: 模型在历史上从未有效识别过任何一次恐慌/恐慌级行情。阈值区间形同虚设。**

---

## 四、改进方案

### 4.1 紧急修复 (P0 — 今天改)

#### A. 新增指数跌幅惩罚项

在 `calc_market_score()` 中新增独立的"指数暴跌惩罚"逻辑:

```python
# 当主要指数跌幅超过阈值时，直接施加非线性惩罚
crash_penalty = 0
for q in realtime_quotes or []:
    chg = q.get("change_percent", 0)
    if chg < -3:
        crash_penalty += (abs(chg) - 3) * 0.03  # -5% → 惩罚-0.06, -7% → -0.12
    elif chg < -5:
        crash_penalty += (abs(chg) - 5) * 0.06  # 加速惩罚

# 不对 market_breadth 内部修改，而是在 composite 合成前作为独立修正项
```

更简单的方案 — 调整 market_breadth 中 index_change 的权重和映射斜率:

```python
# 修改前: index_change 占 market_breadth 的 25%，映射 0.5 + avg_change/10
# 修改后: index_change 占 40%，映射 0.5 + avg_change/5

# 新映射:
# -3% → 0.5 + (-3)/5 = -0.1 → clamp(0, 1) = 0.0  ← 原来是 0.2
# -2% → 0.5 + (-2)/5 = 0.1                       ← 原来是 0.3
# -1% → 0.5 + (-1)/5 = 0.3                       ← 原来是 0.4

sub_scores["index_change"] = max(0.0, min(1.0, 0.5 + avg_change / 5))

# 子因子权重调整:
final = (
    sub_scores["limit_ratio"] * 0.20      # 曾 25%
    + sub_scores["breadth_ratio"] * 0.20  # 曾 25%
    + sub_scores["index_change"] * 0.40   # 曾 25%
    + sub_scores["volume_score"] * 0.20   # 曾 25%
)
```

**效果预估**: 创业板 -3.61% + 上证 -1.5% + 深证 -2.5%，平均约 -2.5%。
- 旧: index_change = 0.25, 贡献 0.25×0.25 = 0.0625
- 新: index_change = 0.0 (clamp), 贡献 0.0×0.25 = 0.0
- market_breadth 从 0.4703 → ~0.35
- composite 从 0.53 → ~0.49

#### B. 修复北向资金阈值

```python
# 修改前:
NORTH_FUND_THRESHOLDS = [
    (100, 0.95), (50, 0.80), (20, 0.70), (0, 0.60),
    (-20, 0.40), (-50, 0.20), (float("-inf"), 0.10),
]

# 修改后: 0 净流入→0.50(中性), 避免基础偏多
NORTH_FUND_THRESHOLDS = [
    (100, 0.95), (50, 0.80), (20, 0.70), (5, 0.55),
    (0, 0.50), (-10, 0.45), (-20, 0.35),
    (-50, 0.20), (float("-inf"), 0.10),
]
```

#### C. emotion_strength 加入方向性

当前 emotion_strength 只衡量"市场活跃度"而非"贪婪/恐慌方向"。
在大跌行情中，即使涨停数不少，也应施加惩罚:

```python
# 在 calc_emotion_strength_score 末尾加入行情修正

# 如果市场整体下跌，情绪强度应被压缩
avg_change = market_data.get("avg_change_pct", 0) if market_data else 0
if avg_change < -1:
    # 市场下跌时，高情绪强度可能是"恐慌性交易"，而非乐观
    # 将分数向 0.5 以下压缩
    fear_factor = min(1.0, abs(avg_change) / 5)  # -5% → 1.0
    final = final * (1 - fear_factor) + 0.3 * fear_factor
```

#### D. 技术面缺失时的保守处理

```python
# 修改前: 无K线 → 返回 0.5
# 修改后: 无K线 → 降低该因子权重或使用指数实时行情代理

def calc_tech_score(self, index_kline=None, realtime_quotes=None):
    if not index_kline or len(index_kline) < 20:
        # 降级: 使用实时行情中的指数涨跌幅作为近似
        if realtime_quotes:
            changes = [q.get("change_percent", 0) for q in realtime_quotes if q.get("change_percent") is not None]
            if changes:
                avg_change = sum(changes) / len(changes)
                momentum = avg_change
                proxy_score = max(0.0, min(1.0, 0.5 + momentum / 10))
                return {"score": round(proxy_score, 4), "detail": {"available": False, "fallback": "realtime"}}
        return {"score": 0.5, "detail": {"available": False}}
```

### 4.2 结构改进 (P1 — 本周完成)

#### E. 新增"恐慌指数"因子 (替代/补充 emotion_strength)

```python
def calc_fear_index(self, market_data: dict) -> dict:
    """
    恐慌指数 = 综合以下信号:
    1. 跌停家数 (绝对值)
    2. 跌幅 > 5% 的家数占比
    3. 炸板率
    4. 波动率 (VIX-like)
    """
    limit_stats = market_data.get("limit_stats", {})
    north_fund = market_data.get("north_fund", {})
    
    limit_down = limit_stats.get("limit_down", 0)
    up_count = north_fund.get("up_count", 0)
    down_count = north_fund.get("down_count", 0)
    
    # 跌停惩罚: 每10只跌停扣0.05分
    ld_penalty = min(0.4, limit_down * 0.005)
    
    # 广度惩罚
    breadth = down_count / max(1, up_count + down_count)
    breadth_penalty = (breadth - 0.5) * 0.5 if breadth > 0.5 else 0
    
    score = 0.7 - ld_penalty - breadth_penalty
    return {"score": max(0.1, min(0.9, score)), ...}
```

#### F. 分市场评估 (至少区分创业板/主板)

```python
# 当创业板跌幅超过主板2倍时，额外触发预警
gem_change = get_index_change("sz399006")
sh_change = get_index_change("sh000001")
if gem_change < -3 and gem_change < sh_change * 1.5:
    # 创业板领跌 → 强化空头信号
    composite_score -= 0.05
```

#### G. 增加非线性激活

在线性加权后增加 sigmoid 类激活，使极端信号更突出:

```python
# 将 0-1 的 composite 做非线性重映射
# 使得 0.3 以下被放大（更恐慌），0.7 以上被放大（更贪婪），中间压缩
def activate(score):
    """sigmoid-like activation centered at 0.5"""
    centered = (score - 0.5) * 6  # 拉伸
    activated = 1 / (1 + math.exp(-centered))
    # 重映射回 0-1
    return activated
```

### 4.3 权重调整方案

| 因子 | 旧权重 | 新权重 | 理由 |
|------|--------|--------|------|
| text_sentiment | 25% | 20% | 社区文本反应滞后，降低依赖 |
| fund_flow | 20% | 20% | 北向/机构仍有参考价值 |
| market_breadth | 25% | 30% | 最直接的行情反映，应提权 |
| technical | 15% | 10% | 数据不稳定，暂降权 |
| emotion_strength | 15% | 10% | 改为方向感知，降权 |
| **fear_index (新增)** | — | **10%** | 跌停/炸板/波动率综合恐惧指标 |

---

## 五、实施建议

### 优先级排序

1. **P0 (今天)**: 修改 market_breadth 的 index_change 映射斜率 + 权重 (A方案)，修复北向阈值 (B方案)
2. **P0 (今天)**: emotion_strength 加入方向修正 (C方案)
3. **P1 (本周)**: 新增 fear_index 因子 (E方案)
4. **P1 (本周)**: 权重调整
5. **P2 (下周)**: 分市场评估 + 非线性激活

### 预期效果

修改后，以 07-28 行情 (创业板 -3.61%) 重新估算:

| 因子 | 旧分 | 新分 |
|------|------|------|
| text_sentiment | 0.4454 (×0.25) | 0.4454 (×0.20) |
| fund_flow | 0.5920 (×0.20) | 0.5920 (×0.20) |
| market_breadth | 0.4703 (×0.25) | ~0.32 (×0.30) ← 核心改善 |
| technical | 0.5000 (×0.15) | ~0.25 (×0.10) ← 降级实时行情 |
| emotion_strength | 0.7177 (×0.15) | ~0.45 (×0.10) ← 方向修正 |
| fear_index | — | ~0.25 (×0.10) |
| **composite** | **0.53** | **~0.38** (偏空) |

07-18 (创业板 -7.2%) 重新估算:
- 旧: 0.435 (偏空)
- 新: ~0.22 (恐慌) ✓

---

## 六、附录: 代码文件清单

- `sentiment/multi_factor.py` — 五因子模型核心 (需修改)
- `sentiment/config.py` — 权重/阈值配置 (需修改)
- `sentiment/analyzer.py` — 文本情感分析 (无需修改)
- `crawl_sentiment.py` — 定时爬虫 (需修改以传递实时行情给technical降级)
- `sentiment_routes.py` — API路由 (无需修改)
