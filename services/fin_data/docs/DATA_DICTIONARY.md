# fin-data 数据字典（Data Dictionary）

> 自动生成：从 MySQL information_schema 抽取。更新日期：2026-08-20。
> 覆盖：新标准 schema（core/market/fundamental/flow/text/ops，41 表）+ 旧库 fin-data（86 表，仅索引）。
> 设计标准：见 /root/.agim-workspaces/agim/PROJECTS/fin-data-data-model-design.md

## 库结构概览

| schema | 表数 | 说明 |
|---|---|---|
| core | 5 | 标的/交易所/日历/行业 |
| market | 5 | 行情 |
| fundamental | 6 | 基本面 |
| flow | 13 | 市场数据/资金流 |
| text | 6 | 文本/研报/公告/快讯 |
| ops | 6 | 任务/巡检/模拟盘 |
| fin-data | 86 | 旧库（迁移中，见文末索引） |

## schema: core

### core.exchanges（7 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| code | varchar(16) | NO | UNI |  |
| name | varchar(64) | YES |  |  |
| country | varchar(8) | YES |  |  |
| timezone | varchar(64) | YES |  |  |
| currency | varchar(8) | YES |  |  |

### core.industry_classification（511 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| standard | varchar(16) | NO | MUL | SW/CSI/GICS |
| level | tinyint | NO |  | 1/2/3 |
| code | varchar(32) | NO |  |  |
| name | varchar(128) | YES |  |  |
| parent_id | bigint | YES |  |  |

### core.instrument_industry_map（17636 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| industry_id | bigint | YES |  |  |
| standard | varchar(16) | NO |  |  |
| level | tinyint | NO |  |  |
| effective_date | date | NO |  |  |
| expire_date | date | YES |  |  |

### core.instruments（35407 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| symbol | varchar(32) | NO | UNI | 归一码 600000.SH / 00700.HK / AAPL.US |
| code | varchar(32) | NO | MUL | 纯代码 |
| market | varchar(8) | NO |  | SH/SZ/BJ/HK/US |
| exchange | varchar(16) | YES |  |  |
| name | varchar(128) | YES | MUL |  |
| name_en | varchar(128) | YES |  |  |
| industry_l1 | varchar(64) | YES |  |  |
| industry_l2 | varchar(64) | YES |  |  |
| industry_l3 | varchar(64) | YES |  |  |
| list_status | char(1) | YES | MUL | L上市/D退市/P暂停 |
| list_date | date | YES |  |  |
| delist_date | date | YES |  |  |
| currency | varchar(8) | YES |  |  |
| is_index | tinyint | NO |  |  |
| source_priority | int | NO |  |  |
| updated_at | datetime | NO |  |  |

### core.trade_calendar（12418 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| market | varchar(8) | NO | MUL |  |
| trade_date | date | NO |  |  |
| is_trade_day | tinyint | NO |  |  |
| holiday_name | varchar(64) | YES |  |  |

## schema: market

### market.adj_factor（321340 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| trade_date | date | NO | MUL |  |
| adj_factor | double | YES |  |  |

### market.daily_basic（363553 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| trade_date | date | NO | MUL |  |
| pe | double | YES |  |  |
| pe_ttm | double | YES |  |  |
| pb | double | YES |  |  |
| ps | double | YES |  |  |
| dv_ratio | double | YES |  |  |
| total_mv | double | YES |  |  |
| circ_mv | double | YES |  |  |
| turnover_rate | double | YES |  |  |
| volume_ratio | double | YES |  |  |

### market.daily_kline（446042 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| trade_date | date | NO | MUL |  |
| open | double | YES |  |  |
| high | double | YES |  |  |
| low | double | YES |  |  |
| close | double | YES |  |  |
| pre_close | double | YES |  |  |
| change | double | YES |  |  |
| pct_chg | double | YES |  |  |
| vol | double | YES |  |  |
| amount | double | YES |  |  |
| vwap | double | YES |  |  |
| cached_at | datetime | YES |  |  |

### market.hk_kline_stats（58652 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| trade_date | date | NO | MUL |  |
| latest_close | double | YES |  |  |
| latest_pct_chg | double | YES |  |  |
| consecutive_red_days | int | NO |  |  |
| red_days_in_period | int | NO |  |  |
| period_days | int | NO |  |  |
| period_change_pct | double | YES |  |  |
| created_at | datetime | YES |  |  |

### market.kline_stats（176971 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| trade_date | date | NO | MUL |  |
| latest_close | double | YES |  |  |
| latest_pct_chg | double | YES |  |  |
| consecutive_red_days | int | NO |  |  |
| red_days_in_period | int | NO |  |  |
| period_days | int | NO |  |  |
| period_change_pct | double | YES |  |  |
| volume | double | YES |  |  |
| volume_ma5 | double | YES |  |  |
| volume_ratio | double | YES |  |  |
| natural_red_days | int | NO |  |  |
| limit_up_days | int | NO |  |  |
| pseudo_red_days | int | NO |  |  |
| weighted_red_score | double | YES |  |  |
| created_at | datetime | YES |  |  |

## schema: fundamental

### fundamental.consensus_estimate（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| forecast_year | int | NO |  |  |
| source | varchar(32) | NO |  |  |
| eps | double | YES |  |  |
| pe | double | YES |  |  |
| pb | double | YES |  |  |
| target_price | double | YES |  |  |
| rating | varchar(16) | YES |  |  |
| analyst_count | int | YES |  |  |

### fundamental.corporate_governance（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| event_type | varchar(24) | NO |  | holder_change/management/dividend/unlock/buyback/pledge |
| event_date | date | NO |  |  |
| detail_json | json | YES |  |  |

### fundamental.earnings_forecast（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| end_date | date | NO |  |  |
| report_type | varchar(8) | NO |  |  |
| type | varchar(16) | YES |  | 预增/预减/扭亏/首亏/续亏/续盈 |
| change_min | double | YES |  |  |
| change_max | double | YES |  |  |
| netprofit_min | double | YES |  |  |
| netprofit_max | double | YES |  |  |

### fundamental.f10_profile（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | UNI |  |
| company_info_json | json | YES |  |  |
| main_business | text | YES |  |  |
| holder_info_json | json | YES |  |  |
| management_json | json | YES |  |  |

### fundamental.fina_indicator（6687 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| end_date | date | NO |  |  |
| ann_date | date | YES |  |  |
| roe | double | YES |  |  |
| roa | double | YES |  |  |
| roe_dt | double | YES |  |  |
| roe_waa | double | YES |  |  |
| grossprofit_margin | double | YES |  |  |
| netprofit_margin | double | YES |  |  |
| ebit_of_gr | double | YES |  |  |
| npta | double | YES |  |  |
| debt_to_assets | double | YES |  |  |
| current_ratio | double | YES |  |  |
| quick_ratio | double | YES |  |  |
| debt_to_eqt | double | YES |  |  |
| inventory_turnover | double | YES |  |  |
| ar_turnover | double | YES |  |  |
| assets_turn | double | YES |  |  |
| ca_turn | double | YES |  |  |
| cashflow_ratio | double | YES |  |  |
| ocfps | double | YES |  |  |
| cfps | double | YES |  |  |
| fcff | double | YES |  |  |
| yoy_netprofit | double | YES |  |  |
| yoy_revenue | double | YES |  |  |
| netprofit_yoy | double | YES |  |  |
| or_yoy | double | YES |  |  |
| op_yoy | double | YES |  |  |
| equity_yoy | double | YES |  |  |
| basic_eps | double | YES |  |  |
| dt_eps | double | YES |  |  |
| bps | double | YES |  |  |
| q_roe | double | YES |  |  |
| cached_at | timestamp | YES |  |  |

### fundamental.financial_statement（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| report_type | varchar(8) | NO |  | Q1/H1/Q3/年报 |
| end_date | date | NO |  |  |
| ann_date | date | YES |  |  |
| statement_type | varchar(8) | NO |  | BS/IS/CF |
| items_json | json | YES |  |  |
| currency | varchar(8) | YES |  |  |
| cached_at | timestamp | YES |  |  |

## schema: flow

### flow.block_trade（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| trade_date | date | NO |  |  |
| seq | int | NO |  |  |
| price | double | YES |  |  |
| vol | double | YES |  |  |
| amount | double | YES |  |  |
| premium | double | YES |  |  |

### flow.concept_topic（12410 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| source | varchar(32) | NO | MUL |  |
| date | date | NO |  |  |
| plate_code | varchar(24) | NO |  |  |
| plate_name | varchar(64) | YES |  |  |
| parent_name | varchar(64) | YES |  |  |
| drive_logic | text | YES |  |  |
| level | varchar(16) | YES |  |  |
| cons_total | int | YES |  |  |
| score | double | YES |  |  |
| factors_json | json | YES |  |  |
| tags_json | json | YES |  |  |

### flow.dragon_tiger（5474 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| trade_date | date | NO | MUL |  |
| seat_type | varchar(24) | NO |  |  |
| seq | int | NO |  |  |
| seat_name | varchar(64) | YES |  |  |
| buy_amt | double | YES |  |  |
| sell_amt | double | YES |  |  |
| net_buy | double | YES |  |  |

### flow.hsgt_flow（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| market | varchar(8) | NO | MUL |  |
| trade_date | date | NO |  |  |
| direction | varchar(16) | NO |  | north/south/ccass |
| net_buy | double | YES |  |  |
| buy | double | YES |  |  |
| sell | double | YES |  |  |

### flow.institutional_holdings（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| report_date | date | NO |  |  |
| holder_type | varchar(32) | NO |  |  |
| holding_shares | double | YES |  |  |
| holding_ratio | double | YES |  |  |
| resonance_level | varchar(16) | YES |  |  |

### flow.macro_indicator（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| source | varchar(32) | NO | MUL |  |
| indicator_code | varchar(32) | NO |  |  |
| period | varchar(24) | NO |  |  |
| value | double | YES |  |  |
| unit | varchar(16) | YES |  |  |
| country | varchar(16) | YES |  |  |
| frequency | varchar(16) | YES |  |  |

### flow.margin（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| trade_date | date | NO |  |  |
| rzye | double | YES |  | 融资余额 |
| rzmre | double | YES |  |  |
| rqye | double | YES |  | 融券余额 |
| rzche | double | YES |  |  |

### flow.money_flow（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| trade_date | date | NO | MUL |  |
| net_mf | double | YES |  |  |
| main_net | double | YES |  |  |
| super_net | double | YES |  |  |
| large_net | double | YES |  |  |
| mid_net | double | YES |  |  |
| small_net | double | YES |  |  |

### flow.popularity（10194 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| date | date | NO | MUL |  |
| rank | int | YES |  |  |
| rank_diff | int | YES |  |  |
| last_pct | double | YES |  |  |
| circulation_value | double | YES |  |  |

### flow.sector_daily（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| industry_id | bigint | NO | MUL |  |
| trade_date | date | NO |  |  |
| open | double | YES |  |  |
| high | double | YES |  |  |
| low | double | YES |  |  |
| close | double | YES |  |  |
| vol | double | YES |  |  |
| pe | double | YES |  |  |
| pb | double | YES |  |  |
| float_mv | double | YES |  |  |

### flow.sentiment（264 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| date | date | NO | MUL |  |
| time | varchar(16) | NO |  |  |
| composite_score | double | YES |  |  |
| level | varchar(16) | YES |  |  |
| action | varchar(16) | YES |  |  |
| direction | varchar(16) | YES |  |  |
| factors_json | json | YES |  |  |
| advice_json | json | YES |  |  |
| distribution_json | json | YES |  |  |

### flow.stock_pool（23928 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| source | varchar(32) | NO | MUL |  |
| date | date | NO |  |  |
| instrument_id | bigint | NO |  |  |
| pool_type | varchar(24) | NO |  |  |
| reason | varchar(128) | YES |  |  |

### flow.topic_stocks（147132 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| topic_id | bigint | NO | MUL |  |
| instrument_id | bigint | NO |  |  |
| date | date | NO |  |  |
| trade_date | date | YES |  |  |
| reason | varchar(128) | YES |  |  |

## schema: text

### text.announcement（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| ann_id | varchar(64) | NO | UNI |  |
| title | varchar(256) | YES |  |  |
| publish_date | date | YES |  |  |
| instrument_id | bigint | YES |  |  |
| type | varchar(32) | YES |  |  |
| url | varchar(256) | YES |  |  |
| content_summary | text | YES |  |  |

### text.news_flash（2802 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| source | varchar(24) | NO | MUL |  |
| seq | varchar(64) | NO |  |  |
| title | varchar(256) | YES |  |  |
| summary | text | YES |  |  |
| create_time | datetime | YES | MUL |  |
| stocks_json | json | YES |  |  |
| tags_json | json | YES |  |  |

### text.onepage_cache（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| instrument_id | bigint | NO | MUL |  |
| page_type | varchar(24) | NO |  |  |
| version | varchar(16) | NO |  |  |
| score_json | json | YES |  |  |
| cards_json | json | YES |  |  |
| llm_raw | json | YES |  |  |
| generated_at | datetime | YES |  |  |

### text.opinion（3521 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| source | varchar(24) | NO | MUL |  |
| ts | datetime | NO |  |  |
| instrument_id | bigint | NO |  |  |
| content | text | YES |  |  |
| sentiment_score | double | YES |  |  |
| mover_type | varchar(32) | YES |  |  |
| tags_json | json | YES |  |  |

### text.research_report（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| report_id | varchar(64) | NO | UNI |  |
| title | varchar(256) | YES |  |  |
| institution | varchar(64) | YES |  |  |
| author | varchar(64) | YES |  |  |
| rating | varchar(16) | YES |  |  |
| publish_date | date | YES |  |  |
| instrument_id | bigint | YES |  |  |
| pdf_path | varchar(256) | YES |  |  |
| summary_json | json | YES |  |  |

### text.strategy_signal（0 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| strategy_id | varchar(32) | NO | MUL |  |
| instrument_id | bigint | NO |  |  |
| signal_date | date | NO |  |  |
| signal_type | varchar(24) | YES |  |  |
| direction | varchar(8) | YES |  |  |
| score | double | YES |  |  |
| factors_json | json | YES |  |  |
| raw_json | json | YES |  |  |

## schema: ops

### ops.job_logs（193 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| job_id | bigint | NO | MUL |  |
| step_id | bigint | YES |  |  |
| level | varchar(8) | YES |  |  |
| message | text | YES |  |  |
| created_at | datetime | NO |  |  |

### ops.job_steps（16 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| job_id | bigint | NO | MUL |  |
| step_name | varchar(64) | NO |  |  |
| status | varchar(16) | YES |  |  |
| progress | int | NO |  |  |
| details | json | YES |  |  |
| started_at | datetime | YES |  |  |
| finished_at | datetime | YES |  |  |

### ops.jobs（20 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| type | varchar(16) | NO | MUL | full_build/incremental/backfill/refresh |
| scope | varchar(64) | YES |  |  |
| status | varchar(16) | NO | MUL | pending/running/paused/failed/done/cancelled |
| progress | int | NO |  | 0-100 |
| total | int | NO |  |  |
| done | int | NO |  |  |
| error | text | YES |  |  |
| last_cursor | json | YES |  |  |
| processed_key | varchar(128) | YES |  |  |
| retry_count | int | NO |  |  |
| max_retry | int | NO |  |  |
| priority | int | NO |  |  |
| depends_on | json | YES |  |  |
| cron_expr | varchar(64) | YES |  |  |
| params | json | YES |  |  |
| started_at | datetime | YES |  |  |
| finished_at | datetime | YES |  |  |
| heartbeat_at | datetime | YES |  |  |
| log | mediumtext | YES |  |  |
| created_at | datetime | NO |  |  |
| updated_at | datetime | NO |  |  |

### ops.quality_alerts（2 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| result_id | bigint | NO | MUL |  |
| level | varchar(8) | YES |  |  |
| message | varchar(512) | YES |  |  |
| channel | varchar(32) | YES |  |  |
| sent_at | datetime | YES |  |  |
| status | varchar(16) | YES |  |  |

### ops.quality_checks（5 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| scope | varchar(64) | NO | MUL |  |
| name | varchar(64) | NO |  |  |
| check_type | varchar(32) | NO |  | coverage/freshness/completeness/consistency/interruption |
| rule | json | YES |  |  |
| threshold | varchar(64) | YES |  |  |
| schedule | varchar(64) | YES |  |  |
| enabled | tinyint | NO |  |  |

### ops.quality_results（60 行）

| 列 | 类型 | 空 | 键 | 说明 |
|---|---|---|---|---|
| id | bigint | NO | PRI |  |
| check_id | bigint | NO | MUL |  |
| run_at | datetime | NO |  |  |
| scope | varchar(64) | YES |  |  |
| result | varchar(8) | NO |  | pass/fail/warn |
| score | double | YES |  |  |
| details | json | YES |  |  |

## 旧库 fin-data（86 表，迁移目标见设计稿 §3.3）

| 表 | 行数 | 迁移去向 |
|---|---|---|
| cron_logs | 7422 | ops.job_logs |
| cron_tasks | 27 | ops.jobs(升级) |
| cz_strategy_holdings | 9161 | — |
| cz_strategy_index_calendar | 80 | — |
| cz_strategy_index_changes | 5068 | — |
| cz_strategy_period_returns | 231 | — |
| cz_strategy_risk_state | 77 | — |
| cz_strategy_stock_returns | 14727 | — |
| cz_strategy_versions | 3 | — |
| daily_kline | 373286 | market.daily_kline(合并) |
| eastmoney_org_trade | 5266 | flow.dragon_tiger |
| emo_mover_interpret | 413698 | text.opinion |
| hk_kline_stats | 58652 | market.kline_stats |
| index_valuation_danjuan | 2 | — |
| industry_categories | 507 | — |
| industry_leader_history | 218221 | — |
| industry_leaders | 5675 | — |
| kline_stats | 176971 | market.kline_stats |
| market_calendar | 0 | core.trade_calendar |
| mirror_a_daily | 362217 | — |
| mirror_a_daily_basic | 358433 | market.daily_basic |
| mirror_a_fina_indicator | 6721 | fundamental.fina_indicator |
| mirror_adj_factor | 315783 | market.adj_factor |
| mirror_fund_nav | 2874 | market.fund_nav |
| mirror_hk_daily | 45028 | market.daily_kline |
| mirror_hk_fina_indicator | 19 | fundamental.fina_indicator |
| mirror_sw_sector_daily | 23839 | market.index_daily |
| mirror_us_daily | 16590 | market.daily_kline |
| mirror_us_fina_indicator | 2 | fundamental.fina_indicator |
| paper_position_signals | 32 | — |
| paper_position_snapshots | 3 | — |
| paper_positions | 32 | — |
| paper_strategy_runs | 21 | — |
| paper_trades | 66 | — |
| sentiment_cache | 242 | flow.sentiment |
| sentiment_popular | 10063 | flow.popularity |
| ths_flash | 2639 | text.news_flash |
| tushare_a_stock_basic | 5837 | — |
| tushare_sync_progress | 597 | — |
| tushare_trade_cal | 12418 | — |
| us_breadth_snapshots | 16 | — |
| us_pe_percentile | 2 | — |
| us_temperature_snapshots | 21 | — |
| us_vix_percentile | 16 | — |
| xuangubao_pool | 22999 | flow.stock_pool |
| yahoo_cdn | 230 | — |
| yp_topic_daily | 12210 | flow.concept_topic |
| yp_topic_stocks | 142541 | flow.topic_stocks |