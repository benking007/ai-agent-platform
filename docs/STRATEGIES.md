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

## 使用说明

- 重启 fin-data 服务后上述接口生效。
- 所有策略均需指定 `date`，依赖当日或历史已抓取数据；若某日某数据源无数据，对应策略结果可能为空或条数较少。
