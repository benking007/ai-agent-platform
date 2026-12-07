---
name: fin-data-resonance
description: >-
  国家队（中央汇金等）宽基 ETF 资金动向监控——五灯共振判定（价格位置/份额流向/
  综合吸筹出货/成交额热度/融资杠杆）、综合概率、历史买卖点、一级供给/退出监测。
  当用户问「国家队在买还是卖」「510300 资金信号」「ETF 机会共振」「宽基份额变化」
  「解禁减持压力」「今天哪些 ETF 值得盯资金面」时使用。数据源：本机 Resonance 服务(8002)
  经 fin-data 聚合层暴露。API 根地址默认 http://localhost:8000，可通过 FIN_DATA_BASE_URL
  配置。需本机 resonance.service 与 fin-data.service 均已启动。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-resonance（国家队 ETF 五灯共振）

把 Resonance（同频 · ETF 国家队共振监控）的资金行为信号接入 fin-data 聚合层，
回答一个投资学问题：**此刻国家队大概率在买还是在卖？信号有多强？**

上游参考版本：`351f9d58152e10efd2447c997b8ee4db66b5ac6a`（OrangesHuang/Resonance）。

## 何时使用

- 「国家队今天在买还是卖？」
- 「510300 资金信号怎么样 / 华泰柏瑞沪深300ETF 国家队动向」
- 「哪些宽基 ETF 出现机会共振 / 危险共振」
- 「ETF 份额在净申购还是净赎回」「宽基有吸筹信号吗」
- 「大盘成交额热度 / 融资杠杆分位」（市场级资金情绪）
- 「未来解禁/股东减持/IPO 抽血压力」（一级供给，与 ETF 共振交叉验证）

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
| composite_signal | ETF | 综合吸筹概率偏高 | 综合出货概率偏高 |
| 成交额热度 | 市场 | 两市成交额分位 ≤20（冷清） | ≥80（过热） |
| 融资杠杆 | 市场 | 融资余额分位 ≤20（冷清） | ≥80（过热） |

**共振判定**：同色灯 ≥3 → 共振。红灯 ≥3 = **危险共振**；绿灯 ≥3 = **机会共振**；否则中性。
> 红 = 风险/涨，绿 = 机会/跌（A 股习惯，与欧美相反）。

**交叉验证纪律**：
1. **看分布不看单只**；优先 `verdict_distribution` 与 `top_opportunity/top_danger`。
2. **市场级灯跨 ETF 应一致**（`market_lights`）。
3. **份额流向是核心**观测（净申购概率 ≥65）。
4. **买卖点是历史事实**，不是买入建议。
5. **一级供给**（`primary_supply`）与 ETF 共振同看：解禁/减持高压力时，机会共振的左侧窗口需更谨慎。

## API（fin-data 聚合层）

### 1. 全市场国家队共振全景

```
GET /api/v1/composite/market-strategy?include=etf_national
GET /api/v1/composite/market-strategy?preset=national
# national = sentiment + resonance + etf_national + primary_supply
GET /api/v1/composite/market-strategy?include=etf_national,primary_supply
```

返回字段 `etf_national`：
- `etf_count` / `pool_source` — **动态**监控池（Resonance `/api/etf/list`，非固定只数）
- `resonance_upstream_tip` — 集成的上游 commit（便于运维核对）
- `verdict_distribution` / `market_lights` / `top_opportunity` / `top_danger` / `detail[]`

返回字段 `primary_supply`（Resonance `/api/supply/overview` 摘要）：
- 未来解禁总额、近 30 日减持总额、IPO 募资节奏、top 个股摘要

### 2. 单只 ETF 国家队信号

```
GET /api/v1/composite/fund-dossier?code=510300&include=resonance
GET /api/v1/composite/fund-dossier?code=510300&preset=signal
```

返回字段 `resonance`：
- `lights` — 五灯（含 `composite_signal`）
- `composite_prob` / `composite_signal` — 从 overview 指标解析（上游已无独立顶层字段）
- `recent_trades` — stable 正式版最近 3 条买卖点
- `strategy_version` — 默认 `stable`
- `strategy_versions` — 该标的可用版本（如 510300/512100/588000/589680 可有 `beta`；512100 另有 `band`）
- `latest_regime` — 部分策略（如 band/hs300）附带的 bull/bear 序列末值

**策略口径（2026-10 上游）**：
- **588000 科创50**：正式版为 `kc50.py` 独立策略（stable）；`beta` 为调试版，非默认。
- **588200 科创芯片**：正式版**复用 588000 的买卖点日期**，在 588200 自身 K 线价格成交（chip 策略）。
- **510300 沪深300**：stable = hs300 牛熊分治；beta = 延伸历史验证版。
- 旧 `/api/resonance/v2/signals/*` 已移除；概率化信号读 `composite_prob` + trades，勿再依赖 `v2_latest`。

### 兜底（聚合层不可用时直查 Resonance）

```
GET http://127.0.0.1:8002/api/etf/list
GET http://127.0.0.1:8002/api/resonance/overview?code=510300
GET http://127.0.0.1:8002/api/resonance/trades?code=510300&version=stable
GET http://127.0.0.1:8002/api/supply/overview
GET http://127.0.0.1:8002/api/sentiment/overview
```

## 步骤（agent 调用纪律）

1. 全景 → `market-strategy?include=etf_national`（需要供给上下文加 `primary_supply`）
2. 单标 → `fund-dossier?code=X&include=resonance`
3. 注意 `_meta.failed_fields`：8002 未启动时字段降级，整体仍 HTTP 200

## 限制

- 监控池以 Resonance `etfs` 表为准（可增删行业/主题 ETF，默认种子约 17 只，非历史文档中的固定 13 只）
- Resonance 服务（8002）需**单独部署/重启**；fin-data 只读集成，不 bundled Resonance 源码
- 数据为最近交易日快照；共振是资金行为观测，非行情预测
