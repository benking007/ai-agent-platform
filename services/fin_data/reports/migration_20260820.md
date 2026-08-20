# fin-data 6 单库 → 单库迁移报告

- 开始时间：2026-08-21 00:20:07 +0800
- 结束时间：2026-08-21 00:20:59 +0800
- 耗时：52.8 秒
- 目标库：`fin-data` @ `rm-bp1456x13rgh9413dio.mysql.rds.aliyuncs.com:3306`
- 方式：`CREATE TABLE ... LIKE` + `INSERT INTO ... SELECT *`（同实例）
- 源库：只读 SELECT；在用老表未 DROP/ALTER/TRUNCATE

## 冲突 3 表处理

| 源表 | 在用老表（禁止覆盖） | 本次目标表 |
|---|---|---|
| `market.daily_kline` | `fin-data.daily_kline` | `fin-data.market_daily_kline` |
| `market.kline_stats` | `fin-data.kline_stats` | `fin-data.market_kline_stats` |
| `market.hk_kline_stats` | `fin-data.hk_kline_stats` | `fin-data.market_hk_kline_stats` |

目标名一律加库前缀，因此不会覆盖上述 3 张在用老表。

## 41 张表迁移对照

| # | 源表 | 目标表 | 源行数 | 目标行数 | 抽样 | 校验 | 备注 |
|---:|---|---|---:|---:|---|---|---|
| 1 | `core.exchanges` | `fin-data.core_exchanges` | 7 | 7 | 5/5 match | pass |  |
| 2 | `core.industry_classification` | `fin-data.core_industry_classification` | 511 | 511 | 5/5 match | pass |  |
| 3 | `core.instrument_industry_map` | `fin-data.core_instrument_industry_map` | 17636 | 17636 | 5/5 match | pass |  |
| 4 | `core.instruments` | `fin-data.core_instruments` | 35407 | 35407 | 5/5 match | pass |  |
| 5 | `core.trade_calendar` | `fin-data.core_trade_calendar` | 12418 | 12418 | 5/5 match | pass |  |
| 6 | `market.adj_factor` | `fin-data.market_adj_factor` | 321340 | 321340 | 5/5 match | pass |  |
| 7 | `market.daily_basic` | `fin-data.market_daily_basic` | 363553 | 363553 | 5/5 match | pass |  |
| 8 | `market.daily_kline` | `fin-data.market_daily_kline` | 446050 | 446050 | 5/5 match | pass | 冲突改名 |
| 9 | `market.hk_kline_stats` | `fin-data.market_hk_kline_stats` | 61319 | 61319 | 5/5 match | pass | 冲突改名 |
| 10 | `market.kline_stats` | `fin-data.market_kline_stats` | 176971 | 176971 | 5/5 match | pass | 冲突改名 |
| 11 | `fundamental.consensus_estimate` | `fin-data.fundamental_consensus_estimate` | 1228 | 1228 | 5/5 match | pass |  |
| 12 | `fundamental.corporate_governance` | `fin-data.fundamental_corporate_governance` | 0 | 0 | 0/5 match | pass |  |
| 13 | `fundamental.earnings_forecast` | `fin-data.fundamental_earnings_forecast` | 0 | 0 | 0/5 match | pass |  |
| 14 | `fundamental.f10_profile` | `fin-data.fundamental_f10_profile` | 23 | 23 | 5/5 match | pass |  |
| 15 | `fundamental.fina_indicator` | `fin-data.fundamental_fina_indicator` | 6687 | 6687 | 5/5 match | pass |  |
| 16 | `fundamental.financial_statement` | `fin-data.fundamental_financial_statement` | 0 | 0 | 0/5 match | pass |  |
| 17 | `flow.block_trade` | `fin-data.flow_block_trade` | 0 | 0 | 0/5 match | pass |  |
| 18 | `flow.concept_topic` | `fin-data.flow_concept_topic` | 12610 | 12610 | 5/5 match | pass |  |
| 19 | `flow.dragon_tiger` | `fin-data.flow_dragon_tiger` | 5474 | 5474 | 5/5 match | pass |  |
| 20 | `flow.hsgt_flow` | `fin-data.flow_hsgt_flow` | 0 | 0 | 0/5 match | pass |  |
| 21 | `flow.institutional_holdings` | `fin-data.flow_institutional_holdings` | 0 | 0 | 0/5 match | pass |  |
| 22 | `flow.macro_indicator` | `fin-data.flow_macro_indicator` | 0 | 0 | 0/5 match | pass |  |
| 23 | `flow.margin` | `fin-data.flow_margin` | 0 | 0 | 0/5 match | pass |  |
| 24 | `flow.money_flow` | `fin-data.flow_money_flow` | 0 | 0 | 0/5 match | pass |  |
| 25 | `flow.popularity` | `fin-data.flow_popularity` | 10197 | 10197 | 5/5 match | pass |  |
| 26 | `flow.sector_daily` | `fin-data.flow_sector_daily` | 0 | 0 | 0/5 match | pass |  |
| 27 | `flow.sentiment` | `fin-data.flow_sentiment` | 264 | 264 | 5/5 match | pass |  |
| 28 | `flow.stock_pool` | `fin-data.flow_stock_pool` | 24233 | 24233 | 5/5 match | pass |  |
| 29 | `flow.topic_stocks` | `fin-data.flow_topic_stocks` | 151742 | 151742 | 5/5 match | pass |  |
| 30 | `text.announcement` | `fin-data.text_announcement` | 2437 | 2437 | 5/5 match | pass |  |
| 31 | `text.news_flash` | `fin-data.text_news_flash` | 2820 | 2820 | 5/5 match | pass |  |
| 32 | `text.onepage_cache` | `fin-data.text_onepage_cache` | 0 | 0 | 0/5 match | pass |  |
| 33 | `text.opinion` | `fin-data.text_opinion` | 3521 | 3521 | 5/5 match | pass |  |
| 34 | `text.research_report` | `fin-data.text_research_report` | 17314 | 17314 | 5/5 match | pass |  |
| 35 | `text.strategy_signal` | `fin-data.text_strategy_signal` | 0 | 0 | 0/5 match | pass |  |
| 36 | `ops.job_logs` | `fin-data.ops_job_logs` | 223 | 223 | 5/5 match | pass |  |
| 37 | `ops.job_steps` | `fin-data.ops_job_steps` | 19 | 19 | 5/5 match | pass |  |
| 38 | `ops.jobs` | `fin-data.ops_jobs` | 23 | 23 | 5/5 match | pass |  |
| 39 | `ops.quality_alerts` | `fin-data.ops_quality_alerts` | 3 | 3 | 3/5 match | pass |  |
| 40 | `ops.quality_checks` | `fin-data.ops_quality_checks` | 5 | 5 | 5/5 match | pass |  |
| 41 | `ops.quality_results` | `fin-data.ops_quality_results` | 71 | 71 | 5/5 match | pass |  |

- 完成：41 / 41；pass=41；fail=0

## 失败项

- 无

## 在用冲突老表行数（迁移前后，证明未覆盖）

| 表 | 迁移前 COUNT(*) | 迁移后 COUNT(*) |
|---|---:|---:|
| `fin-data.daily_kline` | 373286 | 373286 |
| `fin-data.kline_stats` | 176971 | 176971 |
| `fin-data.hk_kline_stats` | 61319 | 61319 |

## 本次新建表

- `fin-data.core_exchanges`
- `fin-data.core_industry_classification`
- `fin-data.core_instrument_industry_map`
- `fin-data.core_instruments`
- `fin-data.core_trade_calendar`
- `fin-data.market_adj_factor`
- `fin-data.market_daily_basic`
- `fin-data.market_daily_kline`
- `fin-data.market_hk_kline_stats`
- `fin-data.market_kline_stats`
- `fin-data.fundamental_consensus_estimate`
- `fin-data.fundamental_corporate_governance`
- `fin-data.fundamental_earnings_forecast`
- `fin-data.fundamental_f10_profile`
- `fin-data.fundamental_fina_indicator`
- `fin-data.fundamental_financial_statement`
- `fin-data.flow_block_trade`
- `fin-data.flow_concept_topic`
- `fin-data.flow_dragon_tiger`
- `fin-data.flow_hsgt_flow`
- `fin-data.flow_institutional_holdings`
- `fin-data.flow_macro_indicator`
- `fin-data.flow_margin`
- `fin-data.flow_money_flow`
- `fin-data.flow_popularity`
- `fin-data.flow_sector_daily`
- `fin-data.flow_sentiment`
- `fin-data.flow_stock_pool`
- `fin-data.flow_topic_stocks`
- `fin-data.text_announcement`
- `fin-data.text_news_flash`
- `fin-data.text_onepage_cache`
- `fin-data.text_opinion`
- `fin-data.text_research_report`
- `fin-data.text_strategy_signal`
- `fin-data.ops_job_logs`
- `fin-data.ops_job_steps`
- `fin-data.ops_jobs`
- `fin-data.ops_quality_alerts`
- `fin-data.ops_quality_checks`
- `fin-data.ops_quality_results`

