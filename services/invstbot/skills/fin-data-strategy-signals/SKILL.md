---
name: fin-data-strategy-signals
description: 策略层信号查询的**统一入口**——"X 有什么信号" / "今天有什么机会" / "多源共振" / "策略层看 X" / "哪些股值得盯" 这类问法走本 skill。哲学是**fin-data 给事实信号矩阵，LLM 自己综合**（不打分、不写"建议买入"）。**2 个端点**：stock-signals（单股多策略信号雷达）+ market-strategy（大盘综述含跨池共振池）。**核心信号**：5 个观察池（机构共识 / 人气+资金共振 / 题材龙头 / 情绪强度 / 行业龙头多源）+ 红K趋势。**多源共振 ≥ 2 池命中 = 高置信**。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-strategy-signals（策略层信号统一入口）

> **退役说明（2026-09-09）**：研究编排（`4c5e7fd` / `cd4acb2` / `cfe4723`）与 screen 模板（`de3e2a1`）已退役。本 skill 按单片手动调用使用；不得自称会自动编排。

**API 根地址**：默认 `http://localhost:8000`，可通过环境变量 `FIN_DATA_BASE_URL` 配置。

## 何时使用

| 用户问法关键词 | 调用端点 | 备注 |
|---|---|---|
| 「600519 有什么信号」「茅台策略层」「按策略层看 X」 | `/composite/stock-signals?code=<6位>` | 单股信号雷达 |
| 「今天有什么机会」「最近多源共振股」「值得盯哪些」「今日热门票池」 | `/composite/market-strategy?date=<YYYY-MM-DD>` | 大盘共振池 |
| 「策略池命中 X 的股」「这只股被几个池点了」 | `/composite/stock-signals?code=...&days=N` | 加 days 看历史窗口 |
| 「6/5 那天哪些股共振」 | `/composite/market-strategy?date=2026-06-05&top_n=20` | 历史回看 |

## 路由纪律（agent 必读）

1. **"信号 / 策略 / 共振 / 命中 / 池"** 这些关键词 → 本 skill 第一候选
2. **"基本面 / 怎么样 / 看看"** → 用 `fin-data-dossier`（基础面综述），不要走本 skill
3. **精确问题**（如 "茅台今天涨多少"）→ 用 atomic skill（`fin-data-realtime-quotes`），不要走本 skill
4. **本 skill 不输出"买入建议"**——返回 `signals[]` 矩阵 + `sources_hit` / `resonance` 数字，LLM 自己说"X 被 3 个池点名 = 多源共振值得关注"
5. **拿到响应后**：
   - 看 `_meta.failed_fields` 是否有降级 source（emo_strength / topic_leaders 偶发慢）
   - 不要 dump 全 JSON 给用户，只摘要"被哪些池命中 / 共振度 / 关键 evidence"

## API 详细：stock-signals（单股信号雷达）

```
GET /api/v1/composite/stock-signals?code=600519&days=5
GET /api/v1/composite/stock-signals?ts_code=600519.SH&days=10
GET /api/v1/composite/stock-signals?code=002421&sources=popular_org,kline_red
```

**输入**：
- `code` 6 位（自动猜 .SH/.SZ）**或** `ts_code` 完整代码
- `days` 往回看几个工作日，默认 5
- `sources` 逗号分隔过滤；空 = 全部 6 个

**6 个信号源**：
| source | 含义 |
|---|---|
| `kline_red` | 连续红 K + 30 日强势（kline_stats） |
| `popular_org` | 人气+资金共振（人气榜 × 机构净买） |
| `org_consensus` | 机构共识（机构净买前 N） |
| `topic_leaders` | 题材龙头（优品题材按成分股数取代表） |
| `emo_strength` | 情绪强度（涨停池 × 异动解读 交集） |
| `industry_leader_consensus` | 行业龙头多源共振 |

**返回 schema**：
```json
{
  "ts_code": "002421.SZ",
  "as_of_date": "2026-06-05",
  "lookback_days": 5,
  "total_signals": 5,
  "sources_hit": ["kline_red", "org_consensus", "popular_org"],
  "sources_queried": ["..."],
  "signals": [
    {
      "source": "kline_red",
      "signal_type": "红 K 趋势",
      "date": "2026-06-06",
      "strength": "high",
      "evidence": {"consecutive_red_days": 9, "period_change_pct": 28, ...}
    },
    ...
  ],
  "_meta": {sources, failed_fields, total_latency_ms},
  "_hint": "fin-data 只给事实信号；多 source 同时命中 = 高置信"
}
```

**性能**：3 个 source 命中 ~3 秒；6 个 source 全查约 5-10 秒。`emo_strength` / `topic_leaders` 上游偶发慢（10s timeout 后字段降级，不影响其它 source）。

## API 详细：market-strategy（大盘策略综述含共振池）

```
GET /api/v1/composite/market-strategy
GET /api/v1/composite/market-strategy?date=2026-06-05&top_n=20
GET /api/v1/composite/market-strategy?preset=minimal
GET /api/v1/composite/market-strategy?include=sentiment,resonance
```

**输入**：
- `date` YYYY-MM-DD，默认 = 最近工作日（周末自动回退周五）
- `top_n` 共振池输出 top N，默认 20
- `preset`：basic（全 4 字段）/ minimal（sentiment + resonance）

**字段**：
- `sentiment` — 五因子情绪快照（score / verdict.action / risk / confidence）
- `resonance` — **★ 核心**：5 个观察池 GROUP BY ts_code，输出"今日多源共振池"
  - 只列 `resonance ≥ 2` 的（多源 = 高置信，单源不算共振）
  - 内含 `pools` 数组（命中的池中文名）+ `evidence_per_pool`
- `sector_top` — 申万一级 top5 涨幅 + top5 跌幅
- `flash` — 最近 8 条同花快讯

**返回示例**：
```json
{
  "date": "2026-06-05",
  "resonance": {
    "pools_ok": 5,
    "pools_queried": 5,
    "candidates_total": 44,
    "resonance_count": 13,
    "items": [
      {
        "code": "002421",
        "name": "达实智能",
        "resonance": 3,
        "pools": ["人气+资金共振", "机构共识", "题材龙头"],
        "evidence_per_pool": {...}
      },
      ...
    ]
  }
}
```

**性能**：basic preset 5-8 秒（resonance 内部 5 池并发，单池 5s timeout）。

## 设计哲学（贯穿）

**为什么不打分？** 散乱策略数据原本就让 Agent 难综合。但解决方案不是 fin-data 替 LLM 打分（会变专家系统、参数固化、用户偏好差异大），而是把数据组织成 LLM 容易做交叉验证的结构。

- `sources_hit: 3` → LLM 自然读"被 3 个角度点名"
- `resonance: 3, pools: [人气+资金, 机构共识, 题材龙头]` → LLM 读"今天最多 3 池共振"

这样既保留 LLM 判断权、又解决数据散乱。**仅作观察池，不构成投资建议**。

## 与其它 skill 的关系

- **`fin-data-dossier`**：基础面综述（行情/财务/资金/公告），与本 skill 互补，不是竞争。问"茅台基本面" → dossier；问"茅台有什么信号" → 本 skill
- **`fin-data-strategies`**：单池查询（按 strategy_id 拿当日 items 全量），适合定向看某一类观察池。本 skill 是**跨池综合**入口
- **`fin-data-kline` / `fin-data-popular` / `fin-data-pool` / `fin-data-emo-mover`** 等：原子 skill，本 skill 内部已并发调用 — 用户直接问综合时不必再调

## 限制

- `emo_strength` / `topic_leaders` 上游 strategies 端点偶发慢（>5s 跳过该池），影响 resonance 完整度
- 周末 / 节假日 date 自动取最近工作日，但 strategies 池可能滞后一天
- 仅 A 股；港股 / 美股策略池暂不支持
