---
name: fin-data-resonance
description: >-
  国家队（中央汇金等）宽基 ETF 资金动向监控——五灯共振判定（价格位置/份额流向/
  交易方向/成交额热度/融资杠杆）、综合吸筹出货概率、历史买卖点、V2 贝叶斯信号。
  当用户问「国家队在买还是卖」「510300 资金信号」「ETF 机会共振」「宽基份额变化」
  「今天哪些 ETF 值得盯资金面」时使用。数据源：本机 Resonance 服务(8002) 经
  fin-data 聚合层暴露。API 根地址默认 http://localhost:8000，可通过 FIN_DATA_BASE_URL
  配置。需本机 resonance.service 与 fin-data.service 均已启动。
---

# fin-data-resonance（国家队 ETF 五灯共振）

把 Resonance（同频 · ETF 国家队共振监控）的资金行为信号接入 fin-data 聚合层，
回答一个投资学问题：**此刻国家队大概率在买还是在卖？信号有多强？**

## 何时使用

- 「国家队今天在买还是卖？」
- 「510300 资金信号怎么样 / 华泰柏瑞沪深300ETF 国家队动向」
- 「哪些宽基 ETF 出现机会共振 / 危险共振」
- 「ETF 份额在净申购还是净赎回」「宽基有吸筹信号吗」
- 「大盘成交额热度 / 融资杠杆分位」（市场级资金情绪）

不适用：
- 只看 ETF 净值/持仓/费率 → `fin-data-dossier` 的 fund-dossier（info/nav/portfolio/manager）
- 查个股多源共振池（人气/机构/题材）→ `fin-data-strategy-signals`（market-strategy 的 resonance 字段）
- 查单股资金流/龙虎榜 → `fin-data-flow-trade` / `fin-data-org-trade`
- 精确查 ETF 日线/实时价 → `fin-data-etf-quote` / `fin-data-realtime-quotes`

## 投资学框架（解读时必读）

国家队护盘/出货通常**经由宽基 ETF 系统性进出**（沪深300/上证50/中证500/1000/科创50/A500/红利等）。
ETF 的份额变化、量价配合、折溢价是其动作的高信噪比观测窗口。系统用五个指标各亮一盏灯：

| 指标 | 维度 | 绿灯（机会/吸筹） | 红灯（风险/出货） |
|---|---|---|---|
| 价格位置 | ETF | 近 60 日区间 ≤40% 低位 | ≥70% 高位 |
| 份额流向 | ETF | 净申购（份额概率 ≥65） | 净赎回（≤30） |
| 交易方向 | ETF | 低位放量吸筹 | 高位放量出货 |
| 成交额热度 | 市场 | 两市成交额分位 ≤20（冷清） | ≥80（过热） |
| 融资杠杆 | 市场 | 融资余额分位 ≤20（冷清） | ≥80（过热） |

**共振判定**：同色灯 ≥3 → 共振。红灯 ≥3 = **危险共振**（出货/过热，警惕回调）；
绿灯 ≥3 = **机会共振**（吸筹/冷清，左侧布局窗口）；否则中性。
> 注意颜色遵循 A 股习惯：红 = 风险/涨，绿 = 机会/跌（与欧美相反）。

**交叉验证纪律**：
1. **看分布不看单只**：单只 ETF 信号噪声大；多只宽基同时机会共振 ≈ 系统性吸筹/护盘，
   同时危险共振 ≈ 系统性出货/过热。优先引用 `verdict_distribution` 与 `top_opportunity/top_danger`。
2. **市场级灯跨 ETF 应一致**：成交额热度/融资杠杆是市场层指标，检查 `market_lights`。
3. **价格位置是锚**：低位（≤40%）出现吸筹 = 左侧机会更强；高位（≥70%）出货 = 风险更实。
4. **份额流向是核心**：国家队入市最直接的观测是 ETF 份额净申购（份额概率 ≥65）。
5. **买卖点是历史事实**：`recent_trades` 是策略层历史 BUY/SELL 记录，用于验证当前信号
   是否处于趋势延续中，不是买入建议。
6. **V2 信号概率化**：`v2_latest` 给出 p_accum（吸筹概率）/ p_dist（出货概率）/
   p_neutral（中性概率），三者之和=1；signal >0 偏吸筹、<0 偏出货。

## API（fin-data 聚合层，均经 /api/v1/composite 挂载）

### 1. 全市场国家队共振全景（先看这个）

```
GET /api/v1/composite/market-strategy?include=etf_national
GET /api/v1/composite/market-strategy?preset=national  # sentiment+resonance+etf_national
```

返回字段 `etf_national`：
- `as_of` — 数据日期（最近交易日）
- `etf_count` / `verdict_distribution` — 13 只宽基的判定分布 {opportunity, danger, neutral, unavailable}
- `market_lights` — 市场级灯（两市成交额分位 / 融资余额分位），跨 ETF 应一致
- `top_opportunity` / `top_danger` — 绿灯最多（机会共振）/ 红灯最多（危险共振）的 top3
- `detail[]` — 每只 ETF：verdict / red_count / green_count / composite_prob /
  composite_signal / lights（五灯 state+value）/ as_of
- `_hint` — 投资学解读提示

### 2. 单只 ETF 国家队信号（看具体标的时用）

```
GET /api/v1/composite/fund-dossier?code=510300&include=resonance
GET /api/v1/composite/fund-dossier?code=510300&preset=signal   # preset=info+resonance
```

返回字段 `resonance`：
- `applicable` — 非场内 ETF（OF/场外）返回 false + reason，此时无共振数据
- `verdict` / `red_count` / `green_count` / `composite_prob` / `composite_signal`
- `lights` — 五灯明细 {state, value, display, note}
- `recent_trades` — 最近 3 条策略层买卖点（date/action/price/reason）
- `strategy_version` — 买卖点策略版本：`stable`（正式版，默认）/ `beta`（调试版）。
  510300/512100/588000 等已升级专属正式版（沪深300 牛熊分治、中证1000 链式、科创50 独立策略），
  588000 另注册 `beta` 调试版（/trades?version=beta）；聚合层默认取 stable 正式版。
- `v2_latest` — V2 贝叶斯信号（anomaly 五维 / p_accum / p_dist / p_neutral / signal）
- `v2_signal_count` / `regime` — V2 信号总数 / 市场状态（bull/bear/range 等）

> 数据覆盖提示：正式版策略按全历史（2019/2020 起）回测校准，本地 Resonance 库
> 若未回填早期数据，`recent_trades` 可能只含近期买卖点（如 510300 仅 2026-07 起）。
> 这是数据覆盖问题，不是信号错误；判断"趋势延续"时以现有字段为准即可。

### 兜底（聚合层不可用时直查 Resonance）

```
GET http://127.0.0.1:8002/api/resonance/overview?code=510300
GET http://127.0.0.1:8002/api/resonance/trades?code=510300
GET http://127.0.0.1:8002/api/resonance/v2/signals/510300
GET http://127.0.0.1:8002/api/sentiment/overview
```

## 步骤（agent 调用纪律）

1. 判断问题层级：
   - 「国家队整体在买/卖」「哪些 ETF 共振」→ **market-strategy?include=etf_national**
   - 「具体某只 ETF（510300/588000…）资金面」→ **fund-dossier?code=X&include=resonance**
   - 两者都要 → 先 market-strategy 看全景，再对 top_opportunity/top_danger 里用户关心的标的
     补 fund-dossier 单只详情
2. 解读时先给结论（如「8/13 数据：13 只宽基中 8 只机会共振、0 只危险共振，
   国家队层面偏吸筹/护盘」），再给关键依据（top3 标的 + 市场级灯），
   **不输出买卖指令**——fin-data 只给事实矩阵，投资决策由用户/LLM 综合。
3. 注意 `_meta.failed_fields`：etf_national 或 resonance 字段降级（如 Resonance 8002 未启动）
   时，明确告知「国家队资金信号当前不可用」，不要编造。
4. 单只 ETF 关注顺序：verdict → composite_prob → 份额流向灯 → 价格位置灯 →
   recent_trades 是否延续 → v2 p_accum/p_dist 是否同向。

## 限制

- 数据为最近交易日（T+0 盘中为实时轮询快照，盘后为当日收盘判定）
- 仅覆盖监控池内 13 只宽基 ETF（沪深300×4/上证50/中证500/中证1000/科创50/科创综指/双创50/中证红利/A500/中证2000）
- 共振判定是**资金行为观测，非行情预测**：绿灯共振可能继续阴跌（左侧），红灯共振可能继续冲高（趋势末端）
- 融资杠杆数据缺失时该灯为灰（gray），不影响其它灯判定
- Resonance 服务（8002）不可用时两个字段按 fin-data 降级规范返回 error，整体接口仍 200
