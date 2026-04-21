# 策略层说明

策略基于 fin-data 多数据源组合生成**观察池**，不构成任何投资建议。

## API 前缀

`/api/v1/strategies`

## 策略列表

`GET /api/v1/strategies`  
返回已实现的策略 id、name、desc。

## 1. 机构共识（org_consensus）

- **逻辑**：指定日期机构净买入前 N，按净买额降序。
- **接口**：`GET /api/v1/strategies/org_consensus?date=YYYY-MM-DD&top=50`
- **参数**：`date` 必填；`top` 默认 50，范围 1–200。
- **数据源**：机构买卖（eastmoney_org_trade）。

## 2. 人气+资金共振（popular_org）

- **逻辑**：当日人气 top 与机构净买 top 的交集。
- **接口**：`GET /api/v1/strategies/popular_org?date=YYYY-MM-DD&top_popular=50&top_org=100`
- **参数**：`date` 必填；`top_popular` 默认 50；`top_org` 默认 100。
- **数据源**：人气股（sentiment_popular）+ 机构买卖。

## 3. 题材龙头（topic_leaders）

- **逻辑**：优品题材按成分股数取前若干题材，每题材取前 K 只作为龙头代表。
- **接口**：`GET /api/v1/strategies/topic_leaders?date=YYYY-MM-DD&max_topics=30&stocks_per_topic=5`
- **参数**：`date` 必填；`max_topics` 默认 30；`stocks_per_topic` 默认 5。
- **数据源**：优品题材（yp_topic）。

## 4. 情绪强度（emo_strength）

- **逻辑**：选股通全涨停相关池与当日情绪异动解读的交集（有涨停且有异动解读的标的）。
- **接口**：`GET /api/v1/strategies/emo_strength?date=YYYY-MM-DD`
- **数据源**：选股通全（limit_up / limit_up_broken / yesterday_limit_up）+ 情绪异动（emo_mover_interpret）。

## 5. 快讯驱动（flash_driven）

- **逻辑**：用关键词筛当日同花快讯（标题/摘要）与当日优品题材（板块名/驱动逻辑），输出「关键词 → 命中快讯 + 相关题材 + 题材成分股」的观察池；不传关键词时使用默认列表（政策、利好、涨停、龙头等）。
- **接口**：`GET /api/v1/strategies/flash_driven?date=YYYY-MM-DD&keywords=利好,涨停&max_flashes=10&max_stocks_per_topic=10`
- **参数**：`date` 必填；`keywords` 可选，逗号分隔，不传则用默认关键词；`max_flashes` 每关键词最多取几条快讯，默认 10；`max_stocks_per_topic` 每题材取几只成分股，默认 10。
- **返回**：`items` 为扁平观察池（keyword, plate_name, stock_code, stock_name, reason, flash_titles）；`groups` 为按关键词分组的详情（flashes + topics）。
- **数据源**：同花快讯（ths_flash）+ 优品题材（yp_topic）。

## 6. 情绪分析（sentiment_analysis）🆕

- **逻辑**：基于五因子模型的综合市场情绪评估，结合逆向投资理论生成操作建议。
- **五因子**：
  - 社区情绪 (25%)：社区帖子 + 同花顺快讯的 NLP 情感分析
  - 资金面 (20%)：北向资金净流入 + 机构龙虎榜净买入方向
  - 市场面 (25%)：涨跌停比 + 涨跌家数比 + 成交额变化 + 指数涨跌幅
  - 技术面 (15%)：沪深300均线偏离度 + 近5日动能 + 波动率
  - 情绪强度 (15%)：涨停池规模 + 连板高度 + 题材集中度
- **操作建议**：基于逆向投资（"别人恐惧时贪婪，别人贪婪时恐惧"），从"重仓买入"到"减仓止盈"七级映射。
- **接口**：
  - `GET /api/v1/sentiment/analysis` — 完整分析
  - `GET /api/v1/sentiment/advice` — 仅操作建议
  - `GET /api/v1/sentiment/factors` — 五因子明细
  - `POST /api/v1/sentiment/refresh` — 手动触发
- **数据源**：社区帖子 + 同花快讯 + AKShare(北向资金/涨跌停/K线) + 机构买卖 + 情绪异动。
- **定时任务**：`crawl_sentiment.py`，建议 cron `*/15 9-15 * * 1-5`（交易时段每 15 分钟）。
- **输出**：分析结果缓存到 `sentiment_cache` 表，API 读缓存 <10ms 响应。同时生成 HTML 可视化报告。

## 7. 行业龙头多源共振（industry_leader_consensus）🆕

- **逻辑**：以 `industry_leaders` 龙头池为基础，对每只在池标的叠加当日四源信号（机构净买、红K线、涨停池），输出**加权综合分排名**。
- **评分公式**：
  ```
  score = base_tier_score × weight_base
        + (top_org + 1 - org_rank) × weight_org        （仅 top_org 内）
        + red_days_in_period × weight_red               （kline top_n）
        + period_change_pct × weight_pct                （kline top_n）
        + limit_up_days × 8 × weight_pool               （涨停池命中）
  ```
  base_tier_score：tier1=30, tier2=20, tier3=10。
- **接口**：`GET /api/v1/strategies/industry_leader_consensus?date=YYYY-MM-DD&industry=&listing=&top_org=100&top_kline=100&limit=100`
- **参数**：
  - `date` 必填
  - `industry` 可选，限定行业代码
  - `listing` 可选，`CN`/`HK`
  - `top_org` / `top_kline` 控制各源扫描深度
  - `limit` 返回前 N 条
- **返回字段**：
  - `items[].score` — 综合分
  - `items[].signals[]` — 分源贡献明细（src, delta, 及源特有字段如 rank/red30/days）
  - `items[].industries[]` — 该票所属全部行业身份
  - `items[].best_tier` — 最高 tier
- **回测**：`GET /api/v1/industry-leaders/backtest/consensus?start=&end=&industry=&listing=&top=&watch=&summary=`
  - 跨日期序列重复运行该策略，输出每日 top、watch 标的 score 时间序列、diff 摘要
- **数据源**：industry_leaders 龙头池 + 机构买卖 + 红K线统计 + 选股宝涨停池。
- **CLI**：`python3 -m industry_leaders.backtest START END --industry --listing --top --watch --summary`

---

## 使用说明

- 重启 fin-data 服务后上述接口生效。
- 所有策略均需指定 `date`，依赖当日或历史已抓取数据；若某日某数据源无数据，对应策略结果可能为空或条数较少。
- 情绪分析策略通过定时任务自动运行，结果缓存在 SQLite 中，无需每次指定 `date`。
