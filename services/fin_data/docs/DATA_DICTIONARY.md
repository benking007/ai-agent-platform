# fin-data 数据字典（单库模型）

> 更新：2026-08-24。表数与线上一致（`information_schema` BASE TABLE = 114）。历史口径：88 基线 + `gold_*` 3（§F）+ `bond_*` 5（§G）+ `realtime_quote_cache` 1（§H）+ `ai_pick_feedback` 1（§I）+ XTick 高频 5（§K）+ A 股看板 3（§J）等；以线上为准。
> 架构与读写路径：[`ARCHITECTURE.md`](./ARCHITECTURE.md)。
> 字段来源：本文件 2026-08-20 多 schema 抽取、`docs/DATABASE.md`、`data_mirror/_schema.py`、迁移/退役报告、建表 SQL。资料没有的标 **待补**，不编造。
> 迁入时行数为 `reports/migration_20260820.md` 的 `COUNT(*)`（精确）；老表行数若引自 `db_inventory.md` 则为 InnoDB **估算**，已注明。

## 库结构概览

| 分组 | 表数 | 说明 |
|---|---:|---|
| `core_*` | 5 | 标的 / 交易所 / 日历 / 行业（来源库 `core`） |
| `market_*` | 9 | 行情 / 红 K（来源库 `market`；**不含** 老表 `market_calendar`）+ XTick 分钟K/竞价/涨跌停/情绪 |
| `fundamental_*` | 6 | 基本面 |
| `flow_*` | 13 | 资金 / 题材 / 情绪 |
| `text_*` | 7 | 快讯 / 研报 / 公告 / 观点 / 多源新闻 |
| `ops_*` | 6 | 任务 / 巡检 |
| `gold_*` | 3 | 贵金属每日快照 / ETF 持仓历史 / CFTC COT（2026-08-21 新增，见 §F） |
| `bond_*` | 5 | 债券快照 / 曲线历史 / 信用长表 / 宏观日表 / ETF 日线（2026-08-21~22 新增，见 §G） |
| `realtime_quote_cache` | 1 | 实时报价 DB 缓存（贵金属/债券 yfinance 依赖三级降级末档，2026-08-22 新增，见 §H） |
| `ai_pick_feedback` | 1 | AI 选基用户反馈（👍/👎/换一批），2026-08-22 新增，见 §I |
| 在用老表 | 40 | 平铺名，crawl / mirror / 运营等 |
| `cz_strategy_*_bak_20260820` | 7 | cz100 回测备份（误删后恢复） |
| **合计** | **与线上一致（114）** | |

---

# A. 前缀新表（46）

## A.1 core_*（5）

### `core_exchanges`

| 项 | 内容 |
|---|---|
| 用途 | 交易所字典 |
| 来源 / 频率 | Phase1 种子写入；非常驻增量。迁入时 7 行 |
| 关键字段 | `id` bigint PRI；`code` varchar(16) UNI；`name`；`country`；`timezone`；`currency` |

### `core_industry_classification`

| 项 | 内容 |
|---|---|
| 用途 | 行业分类树（申万等） |
| 来源 / 频率 | `apply_phase2.py` 灌入。迁入时 511 行 |
| 关键字段 | `id`；`standard` varchar(16)（SW/CSI/GICS）；`level` tinyint（1/2/3）；`code`；`name`；`parent_id` |

### `core_instrument_industry_map`

| 项 | 内容 |
|---|---|
| 用途 | 标的 ↔ 行业（含生效/失效日） |
| 来源 / 频率 | `apply_phase2.py`。迁入时 17636 行 |
| 关键字段 | `id`；`instrument_id`；`industry_id`；`standard`；`level`；`effective_date`；`expire_date` |

### `core_instruments`

| 项 | 内容 |
|---|---|
| 用途 | 产品档案（标的主数据）。权威范围是 A/HK/US 的股票、ETF、指数。唯一键 `symbol`、`(code, market)` |
| 来源 / 频率 | Phase1 自 `tushare_a_stock_basic` 等迁入；`fill_hk_us_basic.py`；美股全量 `crawl/crawl_us_basic.py`（镜像 `us_basic`，venue 另见 `us_daily_adj` 入参）；港股 `crawl/crawl_hk_basic.py` 从 `hk_basic` 回写 `market=HK`；A 股股票工作日 16:10 `crawl/crawl_a_stock_basic.py` 从 `a_stock_basic` 回写沪深京股票（不删行，增量不降级）；A 股 ETF 工作日 16:35 在刷新 `etf_basic` 后 upsert 身份。dual_write / jobs / quality / crawl 的行情任务只读主表。迁入时 35407 行。2026-10-01 起粗类型见 `instrument_type`（`migrations/20261001_instrument_type_governance.sql`） |
| 关键字段 | `id`；`symbol` UNI（归一码 600000.SH / 00700.HK / AAPL.US）；`code`；`market`（SH/SZ/BJ/HK/US，申万指数为 SI）；`exchange`；`name`；`name_en`；`industry_l1/l2/l3`；`list_status`（L/D/P）；`list_date`；`delist_date`；`currency`；`is_index`；`asset_type`（细类，可空）；`instrument_type`（equity/etf/index/other，NULL=未分类）；`governance_flag`（active/unclassified/quarantine）；`list_board`（可空）；`source_priority`；`updated_at` |
| 类型口径 | `instrument_type` 是产品粗类。`asset_type` 保留 EQUITY/ETF/LOF/REIT/SW_INDEX。`is_index=1` 今天只出现在 SI；美股指数入库时与 `instrument_type=index` 一起写成 1。`governance_flag=quarantine` 只隔离，不删除。美股在 `event_us_basic` 启用并跑完完整快照之前，存量仍是 `other` + `unclassified` |
| 卫星表 | `etf_basic` 继续放 A 股 ETF 属性（跟踪指数、类型、份额），主表只收身份。`a_stock_basic` 是 A 股股票列表镜像，`industry` 不折进三级行业。`index_basic` 仍是 Tushare 在线接口。`us_basic` 是美股列表镜像（见下）。`hk_basic` 是港股列表镜像；`list_board` 只在镜像有值时回填。港股 `industry_l1/l2/l3` 尚无全量来源，对账不填。见 `docs/runbooks/hk-product-master.md`、`docs/runbooks/a-share-product-master.md` |

### `core_trade_calendar`

| 项 | 内容 |
|---|---|
| 用途 | 交易日历（jobs/quality/kline 优先读） |
| 来源 / 频率 | Phase1 自 `tushare_trade_cal` / `market_calendar`。迁入时 12418 行。**读优先，仅 Phase1 迁入**：`crawl/` / `jobs/` 无 INSERT/UPDATE（仅 SELECT） |
| 关键字段 | `id`；`market`；`trade_date`；`is_trade_day`；`holiday_name` |

---

## A.2 market_*（9）

### `market_adj_factor`

| 项 | 内容 |
|---|---|
| 用途 | 复权因子 |
| 来源 / 频率 | Phase1 自 `mirror_adj_factor`；`jobs.handlers` incremental（15:10/16:40/22:10）upsert。迁入时 321340 行 |
| 关键字段 | `id`；`instrument_id`；`trade_date`；`adj_factor` |

### `market_daily_basic`

| 项 | 内容 |
|---|---|
| 用途 | 每日估值/换手/市值 |
| 来源 / 频率 | Phase1 自 `mirror_a_daily_basic`；incremental upsert。迁入时 363553 行 |
| 关键字段 | `id`；`instrument_id`；`trade_date`；`pe`；`pe_ttm`；`pb`；`ps`；`dv_ratio`；`total_mv`；`circ_mv`；`turnover_rate`；`volume_ratio` |

### `market_daily_kline`

| 项 | 内容 |
|---|---|
| 用途 | 日线 OHLC（A/港/美/可映射 ETF 与申万共用）；API/题材/红K/quality 优先读。库存的是不复权价，复权因子在 `market_adj_factor` |
| 来源 / 频率 | Phase1 自 `market.daily_kline`（含部分 mirror）；ops incremental 工作日 15:10/16:40/22:10 只拉 A 股并直写。21:00 mirror cron 经 canonical sink 再写 A/HK/申万。A 股 ETF 由 `etf_daily` cron 经 sink 写入（粗类/细类须为 ETF/LOF/REIT）。美股 versioned `us_daily` 默认不启用。迁入时 446050 行。与老表 `daily_kline` 并存。2026-10-01 对照见 §E.5 |
| 关键字段 | phase1 DDL：`id`；`instrument_id`；`trade_date`；`open`；`high`；`low`；`close`；`pre_close`；`change`；`pct_chg`；`vol`；`amount`；`vwap`；`cached_at`。sink 还尝试写 `source`/`fetched_at`/`ingest_run_id`/`raw_hash`/`quality_status`，这五列不在仓库迁移里 |

### `market_hk_kline_stats`

| 项 | 内容 |
|---|---|
| 用途 | 港股红 K / 连续上涨统计 |
| 来源 / 频率 | `crawl_hk_kline_stats.py` 双写（id=19 / crontab 22:40）。迁入时 61319 行 |
| 关键字段 | `id`；`instrument_id`；`trade_date`；`latest_close`；`latest_pct_chg`；`consecutive_red_days`；`red_days_in_period`；`period_days`；`period_change_pct`；`created_at` |

### `market_kline_stats`

| 项 | 内容 |
|---|---|
| 用途 | A 股红 K / 涨跌幅统计（kline API、dashboard、redk） |
| 来源 / 频率 | `crawl_kline_stats.py` 双写（id=9 / crontab 22:30）。迁入时 176971 行 |
| 关键字段 | `id`；`instrument_id`；`trade_date`；`latest_close`；`latest_pct_chg`；`consecutive_red_days`；`red_days_in_period`；`period_days`；`period_change_pct`；`volume`；`volume_ma5`；`volume_ratio`；`natural_red_days`；`limit_up_days`；`pseudo_red_days`；`weighted_red_score`；`created_at` |

### `market_minute_kline`

| 项 | 内容 |
|---|---|
| 用途 | 分钟 K 线（本次只落 1m；`period`/`fq` 列保留扩展） |
| 来源 / 频率 | XTick `/doc/hot/dayupdate?dataType=1m`；交易日 15:40（`xtick_minute1m`，默认停用） |
| 关键字段 | `id`；`instrument_id`；`trade_date`；`ts`；`period`（1m/5m/15m/30m/1h）；`open`/`high`/`low`/`close`；`vol`；`amount`；`fq`（1不复权 2前复权）；`cached_at`。唯一键 `(instrument_id, period, fq, ts)` |

### `market_auction_detail`

| 项 | 内容 |
|---|---|
| 用途 | 集合竞价逐笔详情（9:15-9:25） |
| 来源 / 频率 | XTick `/doc/hot/dayupdate?dataType=bid`（szm/shm/cyb/kcb/bj）；交易日 09:26（`xtick_auction`，默认停用） |
| 关键字段 | `id`；`instrument_id`；`trade_date`；`ts` DATETIME(3)；`price`；`jjl` 累计竞价量；`jje` 累计竞价额；`nol`/`noe` 未匹配量额；`trend`；`cached_at`。唯一键 `(instrument_id, trade_date, ts)` |

### `market_limit_board_daily`

| 项 | 内容 |
|---|---|
| 用途 | 涨跌停 / 炸板 / 连板天梯 |
| 来源 / 频率 | XTick `/doc/hot/board` flag=1/2/3；交易日盘中每 5 分钟（`xtick_limitboard`，默认停用） |
| 关键字段 | `id`；`instrument_id`；`trade_date`；`flag`（1涨停 2跌停 3炸板）；`days` 连板数；`count`；`first_time`/`last_time`；`price`/`amount`；`bv1`/`sv1`/`bp1`/`sp1`；`cached_at`。唯一键 `(instrument_id, trade_date, flag)` |

### `market_auction_emotion_daily`

| 项 | 内容 |
|---|---|
| 用途 | 打板情绪 / 晋级率（全市场单行/日） |
| 来源 / 频率 | XTick `/doc/hot/emotion`；交易日盘中每 5 分钟（`xtick_emotion`，默认停用） |
| 关键字段 | `trade_date` PK；`ztlbnum`/`ztnum`/`dtnum`/`zbnum`/`mhigh`；`jjl` 竞价量占比%；`zbl` 炸板率%；`jj1t2`…`jj5tn` 晋级率；`zb1t2`…`zb5tn` 炸板晋级；`updated_at`；`cached_at` |

---

## A.3 fundamental_*（6）

### `fundamental_consensus_estimate`

| 项 | 内容 |
|---|---|
| 用途 | 同花顺机构一致预期 EPS 等 |
| 来源 / 频率 | `crawl_aspd_consensus.py`（`aspd_consensus_daily`，曾 19:30，全市场易超时）。迁入时 1228 行 |
| 关键字段 | `id`；`instrument_id`；`forecast_year`；`source`；`eps`；`pe`；`pb`；`target_price`；`rating`；`analyst_count` |

### `fundamental_corporate_governance`

| 项 | 内容 |
|---|---|
| 用途 | 公司治理事件占位 |
| 来源 / 频率 | **当前无写入路径**（retire plan A；Phase2「无对应老表」）。迁入时 0 行 |
| 关键字段 | `id`；`instrument_id`；`event_type`（holder_change/management/dividend/unlock/buyback/pledge）；`event_date`；`detail_json` |

### `fundamental_earnings_forecast`

| 项 | 内容 |
|---|---|
| 用途 | 业绩预告（预增/预减等）占位 |
| 来源 / 频率 | **当前无写入路径**（与 consensus 不是同一张表）。迁入时 0 行 |
| 关键字段 | `id`；`instrument_id`；`end_date`；`report_type`；`type`；`change_min/max`；`netprofit_min/max` |

### `fundamental_f10_profile`

| 项 | 内容 |
|---|---|
| 用途 | F10 公司资料 |
| 来源 / 频率 | `crawl_aspd_f10.py`（`aspd_f10_daily`）。迁入时 23 行 |
| 关键字段 | `id`；`instrument_id` UNI；`company_info_json`；`main_business`；`holder_info_json`；`management_json` |

### `fundamental_fina_indicator`

| 项 | 内容 |
|---|---|
| 用途 | 财务指标（ROE/ROA/毛利率等） |
| 来源 / 频率 | Phase2 自 `mirror_*_fina_indicator` **一次迁入**；jobs **无增量 INSERT**。迁入时 6687 行。旧镜像 `MAX(end_date)` 曾为 20260630 |
| 关键字段 | `id`；`instrument_id`；`end_date`；`ann_date`；`roe`；`roa`；`roe_dt`；`roe_waa`；`grossprofit_margin`；`netprofit_margin`；`ebit_of_gr`；`npta`；`debt_to_assets`；`current_ratio`；`quick_ratio`；`debt_to_eqt`；`inventory_turnover`；`ar_turnover`；`assets_turn`；`ca_turn`；`cashflow_ratio`；`ocfps`；`cfps`；`fcff`；`yoy_netprofit`；`yoy_revenue`；`netprofit_yoy`；`or_yoy`；`op_yoy`；`equity_yoy`；`basic_eps`；`dt_eps`；`bps`；`q_roe`；`cached_at` |

### `fundamental_financial_statement`

| 项 | 内容 |
|---|---|
| 用途 | 三大表 JSON 占位 |
| 来源 / 频率 | **当前无写入路径**（三大表走 Tushare 实时 API）。迁入时 0 行 |
| 关键字段 | `id`；`instrument_id`；`report_type`（Q1/H1/Q3/年报）；`end_date`；`ann_date`；`statement_type`（BS/IS/CF）；`items_json`；`currency`；`cached_at` |

---

## A.4 flow_*（13）

### `flow_block_trade`

| 项 | 内容 |
|---|---|
| 用途 | 大宗交易占位 |
| 来源 / 频率 | **当前无写入路径**（Tushare block_trade 实时）。迁入时 0 行 |
| 关键字段 | `id`；`instrument_id`；`trade_date`；`seq`；`price`；`vol`；`amount`；`premium` |

### `flow_concept_topic`

| 项 | 内容 |
|---|---|
| 用途 | 题材/概念日列表（对应老 `yp_topic_daily`） |
| 来源 / 频率 | `crawl_yp_topic.py` 双写 `write_concept_topic`（约 `*/15`）。迁入时 12610 行。列与老表不完全兼容（缺 market/theme_date/raw_json） |
| 关键字段 | `id`；`source`；`date`；`plate_code`；`plate_name`；`parent_name`；`drive_logic`；`level`；`cons_total`；`score`；`factors_json`；`tags_json` |

### `flow_dragon_tiger`

| 项 | 内容 |
|---|---|
| 用途 | 龙虎 / 机构席位（对应老 `eastmoney_org_trade`，列/主键不同） |
| 来源 / 频率 | 写入方=`crawl_eastmoney_org_trade.py` → `dual_write.write_dragon_tiger`（约 `*/25` + 工作日 17:00 eod；幂等 ON DUPLICATE）。`seat_type`=游资/机构（说明含「游资」才标游资，否则机构）。旧表 `eastmoney_org_trade` 已退役（停写 2026-08-20）。迁入时 5474 行 |
| 关键字段 | `id`；`instrument_id`；`trade_date`；`seat_type`；`seq`；`seat_name`；`buy_amt`；`sell_amt`；`net_buy` |

### `flow_hsgt_flow`

| 项 | 内容 |
|---|---|
| 用途 | 沪深港通资金占位 |
| 来源 / 频率 | **当前无写入路径**（`realtime_hsgt_em` 不写库）。迁入时 0 行 |
| 关键字段 | `id`；`market`；`trade_date`；`direction`（north/south/ccass）；`net_buy`；`buy`；`sell` |

### `flow_institutional_holdings`

| 项 | 内容 |
|---|---|
| 用途 | 机构持股 / 共振占位 |
| 来源 / 频率 | **当前无写入路径**。迁入时 0 行 |
| 关键字段 | `id`；`instrument_id`；`report_date`；`holder_type`；`holding_shares`；`holding_ratio`；`resonance_level` |

### `flow_macro_indicator`

| 项 | 内容 |
|---|---|
| 用途 | 宏观指标占位 |
| 来源 / 频率 | **当前无写入路径**（宏观走实时/问财）。迁入时 0 行 |
| 关键字段 | `id`；`source`；`indicator_code`；`period`；`value`；`unit`；`country`；`frequency` |

### `flow_margin`

| 项 | 内容 |
|---|---|
| 用途 | 两融占位 |
| 来源 / 频率 | **当前无写入路径**（Tushare margin 实时）。迁入时 0 行 |
| 关键字段 | `id`；`instrument_id`；`trade_date`；`rzye`（融资余额）；`rzmre`；`rqye`；`rzche` |

### `flow_money_flow`

| 项 | 内容 |
|---|---|
| 用途 | 个股资金流向（特大/大/中/小单净额，单位元） |
| 来源 / 频率 | XTick `/doc/hot/timemoney` per-stock；交易日 15:40（`xtick_moneyflow`，默认停用）。表结构未改 |
| 关键字段 | `id`；`instrument_id`；`trade_date`；`net_mf`（买卖合计净额）；`main_net`（特大+大）；`super_net`/`large_net`/`mid_net`/`small_net`。唯一键 `(instrument_id, trade_date)` |

### `flow_popularity`

| 项 | 内容 |
|---|---|
| 用途 | 人气榜（对应老 `sentiment_popular`） |
| 来源 / 频率 | `crawl_sentiment_popular.py` 双写（约 `*/30`）。迁入时 10197 行 |
| 关键字段 | `id`；`instrument_id`；`date`；`rank`；`rank_diff`；`last_pct`；`circulation_value` |

### `flow_sector_daily`

| 项 | 内容 |
|---|---|
| 用途 | 行业日线占位 |
| 来源 / 频率 | **当前无写入路径**（申万日线在老表 `mirror_sw_sector_daily`）。迁入时 0 行 |
| 关键字段 | `id`；`industry_id`；`trade_date`；`open`；`high`；`low`；`close`；`vol`；`pe`；`pb`；`float_mv` |

### `flow_sentiment`

| 项 | 内容 |
|---|---|
| 用途 | 五因子情绪缓存（对应老 `sentiment_cache`） |
| 来源 / 频率 | `crawl_sentiment.py` 双写（盘中约每 15 分钟）。迁入时 264 行 |
| 关键字段 | `id`；`date`；`time`；`composite_score`；`level`；`action`；`direction`；`factors_json`；`advice_json`；`distribution_json` |

### `flow_stock_pool`

| 项 | 内容 |
|---|---|
| 用途 | 选股池（对应老 `xuangubao_pool`，instrument_id 模型不同） |
| 来源 / 频率 | `crawl_xuangubao_pool.py` 双写（约 `*/19`）。迁入时 24233 行 |
| 关键字段 | `id`；`source`；`date`；`instrument_id`；`pool_type`；`reason` |

### `flow_topic_stocks`

| 项 | 内容 |
|---|---|
| 用途 | 题材成分股（对应老 `yp_topic_stocks`） |
| 来源 / 频率 | 随 `crawl_yp_topic.py` 双写。迁入时 151742 行。缺 stock_code/name/raw_json |
| 关键字段 | `id`；`topic_id`；`instrument_id`；`date`；`trade_date`；`reason` |

---

## A.5 text_*（7）

### `text_announcement`

| 项 | 内容 |
|---|---|
| 用途 | 个股公告 |
| 来源 / 频率 | `crawl_aspd_announcements.py`（`aspd_announcements_daily`）。迁入时 2437 行 |
| 关键字段 | `id`；`ann_id` UNI；`title`；`publish_date`；`instrument_id`；`type`；`url`；`content_summary` |

### `text_news_flash`

| 项 | 内容 |
|---|---|
| 用途 | 快讯（对应老 `ths_flash`，列不同） |
| 来源 / 频率 | `crawl_ths_flash.py`（APScheduler `*/10`，默认只写本表）。`/a-share-news` 与 sources API 优先读本表。迁入时 2820 行 |
| 关键字段 | `id`；`source`；`seq`；`title`；`summary`；`create_time`；`stocks_json`；`tags_json` |

### `text_onepage_cache`

| 项 | 内容 |
|---|---|
| 用途 | 一页纸 LLM 缓存占位 |
| 来源 / 频率 | **当前无写入路径**（不落此表；运行时文件 `data/onepage_cache/`，retire plan C）。迁入时 0 行 |
| 关键字段 | `id`；`instrument_id`；`page_type`；`version`；`score_json`；`cards_json`；`llm_raw`；`generated_at` |

### `text_opinion`

| 项 | 内容 |
|---|---|
| 用途 | 异动/观点（对应老 `emo_mover_interpret`；历史远少于老表，读路径可能断崖回退） |
| 来源 / 频率 | `crawl_emo_mover_interpret.py` 双写（约 `*/8`）。迁入时 3521 行 |
| 关键字段 | `id`；`source`；`ts`；`instrument_id`；`content`；`sentiment_score`；`mover_type`；`tags_json` |

### `text_research_report`

| 项 | 内容 |
|---|---|
| 用途 | 研报列表 |
| 来源 / 频率 | `crawl_aspd_research.py`（`aspd_research_daily`）。迁入时 17314 行 |
| 关键字段 | `id`；`report_id` UNI；`title`；`institution`；`author`；`rating`；`publish_date`；`instrument_id`；`pdf_path`；`summary_json` |

### `text_strategy_signal`

| 项 | 内容 |
|---|---|
| 用途 | 策略信号落库占位 |
| 来源 / 频率 | **当前无写入路径**（不落库；dossier 每次 HTTP 拉 strategies API）。迁入时 0 行 |
| 关键字段 | `id`；`strategy_id`；`instrument_id`；`signal_date`；`signal_type`；`direction`；`score`；`factors_json`；`raw_json` |

### `text_news_multi_source`

| 项 | 内容 |
|---|---|
| 用途 | 多源财经新闻（新浪/财联社/格隆汇/华尔街见闻/凤凰/同花顺/东财/雪球等） |
| 来源 / 频率 | XTick `/doc/hot/news`；交易日盘中每 10 分钟增量（`xtick_news`，默认停用） |
| 关键字段 | `id`；`plat_id`；`plat_name`；`news_id`；`pub_time`；`title`；`info`；`url`；`cached_at`。唯一键 `(plat_id, news_id)` |

---

## A.6 ops_*（6）

### `ops_job_logs`

| 项 | 内容 |
|---|---|
| 用途 | 作业引擎日志（与 `cron_logs` 两套引擎） |
| 来源 / 频率 | `jobs/job_manager.py` append。迁入时 223 行 |
| 关键字段 | `id`；`job_id`；`step_id`；`level`；`message`；`created_at` |

### `ops_job_steps`

| 项 | 内容 |
|---|---|
| 用途 | 作业步骤 |
| 来源 / 频率 | `job_manager.py`。迁入时 19 行 |
| 关键字段 | `id`；`job_id`；`step_name`；`status`；`progress`；`details`；`started_at`；`finished_at` |

### `ops_jobs`

| 项 | 内容 |
|---|---|
| 用途 | 作业主表（incremental / quality 等） |
| 来源 / 频率 | `job_manager.py` create/update；dashboard `/api/v1/jobs`。迁入时 23 行 |
| 关键字段 | `id`；`type`（full_build/incremental/backfill/refresh）；`scope`；`status`（pending/running/paused/failed/done/cancelled）；`progress`；`total`；`done`；`error`；`last_cursor`；`processed_key`；`retry_count`；`max_retry`；`priority`；`depends_on`；`cron_expr`；`params`；`started_at`；`finished_at`；`heartbeat_at`；`log`；`created_at`；`updated_at` |

### `ops_quality_alerts`

| 项 | 内容 |
|---|---|
| 用途 | 质量巡检告警投递 |
| 来源 / 频率 | `quality_store.py`。迁入时 3 行 |
| 关键字段 | `id`；`result_id`；`level`；`message`；`channel`；`sent_at`；`status` |

### `ops_quality_checks`

| 项 | 内容 |
|---|---|
| 用途 | 巡检规则定义 |
| 来源 / 频率 | `quality_store.py`（种子/配置）。迁入时 5 行 |
| 关键字段 | `id`；`scope`；`name`；`check_type`（coverage/freshness/completeness/consistency/interruption）；`rule`；`threshold`；`schedule`；`enabled` |

### `ops_quality_results`

| 项 | 内容 |
|---|---|
| 用途 | 巡检运行结果 |
| 来源 / 频率 | quality cron 23:30。迁入时 71 行 |
| 关键字段 | `id`；`check_id`；`run_at`；`scope`；`result`（pass/fail/warn）；`score`；`details` |

---

# B. 在用老表（40）

行数若标「估算」来自 2026-08-21 00:14 `db_inventory.md` 的 `TABLE_ROWS`。

## B.1 双写旧源 / 行情平铺

### `ths_flash`

| 项 | 内容 |
|---|---|
| 用途 | 同花顺快讯原始明细 |
| 来源 / 频率 | `crawl_ths_flash.py`（仅 `FIN_DATA_LEGACY_WRITE=1` 时写）。2026-08-20 后默认停写；今日快讯看 `text_news_flash`。API 新表优先 + 回退本表 |
| 关键字段 | `id`；`seq`；`title`；`summary`；`create_time`；`update_time`；`url`；`app_url`；`share_url`；`type`；`pic_url`；`source`；`read_amount`；`share_amount`；`stocks_json`；`fields_json`；`tags_json`；`date`；`created_at`（`docs/DATABASE.md`） |

### `yp_topic_daily`

| 项 | 内容 |
|---|---|
| 用途 | 优品题材按日列表 |
| 来源 / 频率 | `crawl_yp_topic.py`（legacy 开关） |
| 关键字段 | `id`；`source_id`；`date`；`crawl_date`；`plate_code`；`plate_name`；`parent_name`；`drive_logic`；`level`；`cons_total`；`market`；`create_time_ts`；`update_time_ts`；`raw_json`；`created_at`。唯一键 `(source_id, date, plate_code)` |

### `yp_topic_stocks`

| 项 | 内容 |
|---|---|
| 用途 | 题材成分股 |
| 来源 / 频率 | 随 yp_topic crawl |
| 关键字段 | `id`；`topic_id`；`date`；`stock_code`；`stock_name`；`market`；`reason`；`rank`；`raw_json` |

### `xuangubao_pool`

| 项 | 内容 |
|---|---|
| 用途 | 选股宝涨跌池 |
| 来源 / 频率 | `crawl_xuangubao_pool.py` |
| 关键字段 | `id`；`date`；`pool_name`；`symbol`；`stock_chi_name`；`price`；`change_percent`；`limit_up_days`；`break_limit_up_times`；`first_limit_up`；`last_limit_up`；`surge_reason`；`rank`；`raw_json`；`created_at` |

### `eastmoney_org_trade`

| 项 | 内容 |
|---|---|
| 用途 | 东财机构买卖汇总（读链 fallback） |
| 来源 / 频率 | 已退役停写（2026-08-20，`FIN_DATA_LEGACY_WRITE=off`）。现写入方=`flow_dragon_tiger` via `crawl_eastmoney_org_trade` / `dual_write`。本表仅作 `build_dragon_tiger` org_items 回退 |
| 关键字段 | `id`；`date`；`secucode`；`security_code`；`security_name_abbr`；`close_price`；`change_rate`；`buy_amt`；`sell_amt`；`net_buy_amt`；`explanation`；`market`；`buy_count`；`sell_count`；`rank`；`raw_json`；`created_at` |

### `emo_mover_interpret`

| 项 | 内容 |
|---|---|
| 用途 | 情绪异动解读（体量远大于 `text_opinion`） |
| 来源 / 频率 | `crawl_emo_mover_interpret.py`。估算约 35 万行 |
| 关键字段 | `id`；`ts`；`date`；`symbol`；`name`；`mover_type`；`title`；`content`；`tags_json`；`source`；`raw_json`；`created_at` |

### `sentiment_popular`

| 项 | 内容 |
|---|---|
| 用途 | 同花顺人气榜 TopN |
| 来源 / 频率 | `crawl_sentiment_popular.py` |
| 关键字段 | `id`；`date`；`symbol_code`；`symbol_name`；`circulation_value`；`last_price`；`last_pct`；`rank`；`rank_diff`；`update_time`；`raw_json`；`created_at`。UNIQUE `(date, symbol_code)`（`core/db.py` SCHEMA） |

### `sentiment_cache`

| 项 | 内容 |
|---|---|
| 用途 | 五因子情绪分析缓存 |
| 来源 / 频率 | `crawl_sentiment.py`（交易时段约每 15 分钟） |
| 关键字段 | `id`；`date`；`time`；`composite_score`；`level`；`action`；`direction`；`factors_json`；`advice_json`；`distribution_json`；`keywords_json`；`market_summary_json`；`dynamic_tips_json`；`report_filename`；`is_mock`；`post_count`；`flash_count`；`elapsed_seconds`；`created_at`。UNIQUE `(date, time)` |

### `daily_kline`

| 项 | 内容 |
|---|---|
| 用途 | 老平铺日线；读已优先 `market_daily_kline`。无独立增量 cron |
| 来源 / 频率 | 历史写入；`db.upsert_daily_kline` 无 dual_write。迁入复核时 COUNT(*)=373286 |
| 关键字段 | `id`；`trade_date`；`ts_code`；`code`；`name`；`open`；`close`；`high`；`low`；`pct_chg`；`vol`；`amount`；`created_at`。UNIQUE `(trade_date, ts_code)` |

### `kline_stats`

| 项 | 内容 |
|---|---|
| 用途 | 老 A 股红 K 表；API/health 优先 `market_kline_stats` |
| 来源 / 频率 | `crawl_kline_stats.py`（legacy 开关）+ crontab 22:30 |
| 关键字段 | `id`；`date`；`ts_code`；`code`；`name`；`latest_close`；`latest_pct_chg`；`consecutive_red_days`；`red_days_in_period`；`period_days`；`period_change_pct`；`volume`；`volume_ma5`；`volume_ratio`；`natural_red_days`；`limit_up_days`；`pseudo_red_days`；`weighted_red_score`；`created_at`。UNIQUE `(date, ts_code)`。注意新表日期列名为 `trade_date` |

### `hk_kline_stats`

| 项 | 内容 |
|---|---|
| 用途 | 老港股红 K；优先读 `market_hk_kline_stats` |
| 来源 / 频率 | `crawl_hk_kline_stats.py` |
| 关键字段 | `id`；`date`；`ts_code`；`code`；`name`；`latest_close`；`latest_pct_chg`；`consecutive_red_days`；`red_days_in_period`；`period_days`；`period_change_pct`；`created_at`。UNIQUE `(date, ts_code)` |

---

## B.2 Tushare 镜像（10）

通用：`PRIMARY KEY (ts_code, trade_date)`（基金净值为 `nav_date`；财务为 `end_date`）；`cached_at`；`data_mirror` 21:00 cron + API 读穿可补写。字段对齐 Tushare 接口（`data_mirror/_schema.py`）。

### `mirror_a_daily`

| 项 | 内容 |
|---|---|
| 用途 | A 股日线镜像（不复权）；红 K 计算源之一 |
| 来源 / 频率 | Tushare `daily`；data_mirror 日更 + 读穿 |
| 关键字段 | `ts_code`；`trade_date`；`open`；`high`；`low`；`close`；`pre_close`；`change`；`pct_chg`；`vol`；`amount`；`cached_at` |

### `mirror_a_daily_basic`

| 项 | 内容 |
|---|---|
| 用途 | A 股每日指标镜像 |
| 来源 / 频率 | Tushare `daily_basic` |
| 关键字段 | `ts_code`；`trade_date`；`close`；`turnover_rate`；`turnover_rate_f`；`volume_ratio`；`pe`；`pe_ttm`；`pb`；`ps`；`ps_ttm`；`dv_ratio`；`dv_ttm`；`total_share`；`float_share`；`free_share`；`total_mv`；`circ_mv`；`cached_at` |

### `mirror_adj_factor`

| 项 | 内容 |
|---|---|
| 用途 | 复权因子镜像 |
| 来源 / 频率 | Tushare `adj_factor` |
| 关键字段 | `ts_code`；`trade_date`；`adj_factor`；`cached_at` |

### `mirror_hk_daily`

| 项 | 内容 |
|---|---|
| 用途 | 港股日线镜像 |
| 来源 / 频率 | Tushare `hk_daily` |
| 关键字段 | 同 `mirror_a_daily` 日线列 |

### `mirror_us_daily`

| 项 | 内容 |
|---|---|
| 用途 | 美股日线镜像（不复权） |
| 来源 / 频率 | Tushare `us_daily`。不在 21:00 默认 cron 里。versioned `us_daily` v2 按交易日分页，seed 后 `enabled=0`。按标的兜底还会经 Yahoo/Google 写入 |
| 关键字段 | `ts_code`；`trade_date`；`close`；`open`；`high`；`low`；`pre_close`；`pct_change`；`vol`；`amount`；`vwap`；`source`；`fetched_at`；`as_of`；`cached_at`（见 `data_mirror/_schema.py`） |

### `mirror_fund_nav`

| 项 | 内容 |
|---|---|
| 用途 | 公募基金净值镜像 |
| 来源 / 频率 | Tushare `fund_nav` |
| 关键字段 | `ts_code`；`nav_date`；`ann_date`；`unit_nav`；`accum_nav`；`accum_div`；`net_asset`；`total_netasset`；`adj_nav`；`update_flag`；`cached_at` |

### `mirror_a_fina_indicator`

| 项 | 内容 |
|---|---|
| 用途 | A 股财务指标镜像（精简约 30 字段） |
| 来源 / 频率 | Tushare；**日更 cron 排除** fina（`_cron.py`）；读穿偶发写。无对应新表增量 |
| 关键字段 | `ts_code`；`end_date`；`ann_date`；`eps`；`dt_eps`；`basic_eps_yoy`；`bps`；`ocfps`；`cfps`；`gross_margin`；`grossprofit_margin`；`netprofit_margin`；`roe`；`roe_dt`；`roe_waa`；`roe_yearly`；`roe_yoy`；`roa`；`roa_yearly`；`ar_turn`；`assets_turn`；`debt_to_assets`；`current_ratio`；`quick_ratio`；`op_yoy`；`or_yoy`；`tr_yoy`；`netprofit_yoy`；`dt_netprofit_yoy`；`assets_yoy`；`eqt_yoy`；`cached_at` |

### `mirror_hk_fina_indicator`

| 项 | 内容 |
|---|---|
| 用途 | 港股财务指标镜像（精简） |
| 来源 / 频率 | Tushare；读穿 |
| 关键字段 | `ts_code`；`end_date`；`name`；`report_type`；`std_report_date`；`operate_income`；`operate_income_yoy`；`operate_income_qoq`；`gross_profit`；`gross_profit_yoy`；`gross_profit_ratio`；`holder_profit`；`holder_profit_yoy`；`basic_eps`；`diluted_eps`；`eps_ttm`；`bps`；`per_oi`；`per_netcash_operate`；`cached_at` |

### `mirror_us_fina_indicator`

| 项 | 内容 |
|---|---|
| 用途 | 美股财务指标镜像（精简） |
| 来源 / 频率 | Tushare；读穿 |
| 关键字段 | `ts_code`；`end_date`；`security_name_abbr`；`report_type`；`ind_type`；`date_type`；`currency`；`notice_date`；`operate_income`；`operate_income_yoy`；`gross_profit`；`gross_profit_yoy`；`parent_holder_netprofit`；`parent_holder_netprofit_yoy`；`basic_eps`；`diluted_eps`；`gross_profit_ratio`；`net_profit_ratio`；`roe_avg`；`roa`；`cached_at` |

### `mirror_sw_sector_daily`

| 项 | 内容 |
|---|---|
| 用途 | 申万行业日线镜像（设计稿曾对应未建的 `market.index_daily`） |
| 来源 / 频率 | Tushare `sw_daily` |
| 关键字段 | `ts_code`；`trade_date`；`name`；`open`；`low`；`high`；`close`；`change`；`pct_change`；`vol`；`amount`；`pe`；`pb`；`float_mv`；`total_mv`；`cached_at` |

---

## B.3 行业龙头（3）

来源：`industry_leaders/schema.py`；日归集 cron + 种子 pack。无对应前缀业务表。

### `industry_categories`

| 项 | 内容 |
|---|---|
| 用途 | 行业分类（运营树，与 `core_industry_classification` 不同源） |
| 来源 / 频率 | 种子 / importer |
| 关键字段 | `id`；`code` UNI；`name`；`parent_code`；`level`；`source`（manual/sw/em/yp_topic）；`description`；`created_at`；`updated_at` |

### `industry_leaders`

| 项 | 内容 |
|---|---|
| 用途 | 龙头池 |
| 来源 / 频率 | 手工 + yp_topic/org_trade/kline/xuangubao/auto_consensus；日衰减/降级 |
| 关键字段 | `id`；`industry_code`；`stock_code`；`stock_name`；`listing`（CN/HK）；`tier`；`tag`；`source`；`reason`；`score`；`start_date`；`end_date`；`extra_json`；`created_at`；`updated_at`。UNIQUE `(industry_code, stock_code, listing, start_date)` |

### `industry_leader_history`

| 项 | 内容 |
|---|---|
| 用途 | 入退池 / 升降级 / 衰减轨迹 |
| 来源 / 频率 | 随龙头变更 |
| 关键字段 | `id`；`leader_id`；`industry_code`；`stock_code`；`change_type`；`from_value`；`to_value`；`note`；`created_at` |

---

## B.4 模拟盘（6）

来源：`paper_trade` 引擎 + cron（weekly_buy / daily_sell / snapshot）。`market_calendar` 0 行，实际日历走 `tushare_trade_cal` / `core_trade_calendar`。

### `market_calendar`

| 项 | 内容 |
|---|---|
| 用途 | 模拟盘交易日历（空） |
| 来源 / 频率 | 设计给 paper_trade；当前 0 行 |
| 关键字段 | `id`；`market`；`trade_date`；`is_trade_day`；`holiday_name`；`remark`；`created_at`；`updated_at`。UNIQUE `(market, trade_date)` |

### `paper_strategy_runs`

| 项 | 内容 |
|---|---|
| 用途 | 策略运行批次 |
| 来源 / 频率 | paper_trade 开仓/执行 |
| 关键字段 | `id`；`strategy_name`；`strategy_version`；`run_time`；`trade_date`；`is_trade_day`；`status`；`core_count`；`watch_count`；`skipped_count`；`report_path`；`raw_result_json`；`remark`；`created_at`；`updated_at` |

### `paper_positions`

| 项 | 内容 |
|---|---|
| 用途 | 持仓主表 |
| 来源 / 频率 | paper_trade |
| 关键字段 | `id`；`strategy_run_id`；`strategy_name`；`strategy_version`；`pool_type`；`symbol`；`stock_name`；`buy_signal_time`；`buy_time`；`buy_price`；`quantity`；`planned_sell_date`；`sell_*`；`holding_days`；`latest_price`；`latest/max/min_return_rate`；`signal_count`；`last_signal_time`；`benchmark_*`；`excess_return_rate`；`status`；`close_reason`；`price_source`；`remark`；`created_at`；`updated_at` |

### `paper_trades`

| 项 | 内容 |
|---|---|
| 用途 | 成交流水 |
| 来源 / 频率 | 开平仓 |
| 关键字段 | `id`；`position_id`；`side`；`symbol`；`stock_name`；`trade_time`；`price`；`quantity`；`amount`；`price_source`；`remark`；`created_at` |

### `paper_position_snapshots`

| 项 | 内容 |
|---|---|
| 用途 | 持仓快照 |
| 来源 / 频率 | weekly_snapshot 等 |
| 关键字段 | `id`；`position_id`；`snapshot_time`；`price`；`return_rate`；`holding_days`；`created_at` |

### `paper_position_signals`

| 项 | 内容 |
|---|---|
| 用途 | 信号命中 |
| 来源 / 频率 | 策略信号写入 |
| 关键字段 | `id`；`strategy_run_id`；`position_id`；`symbol`；`stock_name`；`pool_type`；`signal_time`；`action`；`signal_score`；`raw_signal_json`；`remark`；`created_at` |

---

## B.5 调度（2）

### `cron_tasks`

| 项 | 内容 |
|---|---|
| 用途 | APScheduler 业务任务定义 |
| 来源 / 频率 | `cron_store.init` / 管理 API 写；启动 `reload_jobs` |
| 关键字段 | `id`；`source_id`；`label`；`cron_expr`；`enabled`；`created_at`；`updated_at` |

### `cron_logs`

| 项 | 内容 |
|---|---|
| 用途 | 业务 cron 执行日志（与 `ops_job_logs` 分离） |
| 来源 / 频率 | 每次 `run_task_impl` |
| 关键字段 | `id`；`task_id`；`started_at`；`finished_at`；`status`（running/success/failed）；`output`；`error_msg` |

---

## B.6 美股温度 / 蛋卷（5）

来源：`composite_routes/us_temperature.py`；`danjuan_pe_refresh` 每月 1 日 04:00（id=27）。DDL：`migrations/20260730_*.sql`。

### `us_temperature_snapshots`

| 项 | 内容 |
|---|---|
| 用途 | 美股温度计快照 |
| 来源 / 频率 | us_temperature 路由生成 |
| 关键字段 | `id`；`index_code`（SPX/NDX）；`date`；`temperature`；`zone_label`；`quality_grade`；`is_stale`；`factors` JSON；`sentiment` JSON；`source_as_of_map` JSON；`generated_at`。UNIQUE `(index_code, date)` |

### `us_breadth_snapshots`

| 项 | 内容 |
|---|---|
| 用途 | 市场宽度 |
| 来源 / 频率 | 同上 |
| 关键字段 | `id`；`index_code`；`date`；`breadth_score`；`sample_size`；`target_size`；`coverage_pct`；`source`；`quality`；`generated_at` |

### `us_pe_percentile`

| 项 | 内容 |
|---|---|
| 用途 | PE 10 年分位 |
| 来源 / 频率 | 默认源标注 `multpl+yahoo` |
| 关键字段 | `id`；`as_of_month`；`pe_value`；`percentile_10y`；`eps_value`；`source`；`generated_at` |

### `us_vix_percentile`

| 项 | 内容 |
|---|---|
| 用途 | VIX 5 年分位 |
| 来源 / 频率 | 默认源标注 `fred+yahoo` |
| 关键字段 | `id`；`date`；`vix_value`；`percentile_5y`；`source`；`generated_at` |

### `index_valuation_danjuan`

| 项 | 内容 |
|---|---|
| 用途 | 蛋卷指数估值（仍月更，retire plan 默认不要归档） |
| 来源 / 频率 | cron id=27 `0 4 1 * *`；上次 fetched 文档记载 2026-08-01 |
| 关键字段 | `id`；`index_code`（NDX/SP500）；`pe_ttm`；`pe_percentile`；`pe_median`；`pe_opportunity`；`pe_danger`；`pe_history` JSON；`fetched_at`。UNIQUE `index_code` |

---

## B.7 其它老表（4）

### `tushare_a_stock_basic`

| 项 | 内容 |
|---|---|
| 用途 | Tushare A 股基础列表；API **无读**；主数据在 `core_instruments`；crawl_kline 人名映射兜底 |
| 来源 / 频率 | 历史 Tushare 同步；无退役标记 |
| 关键字段 | 完整列（归档 dump `tushare_a_stock_basic_bak_20260819_archived.sql` 的 `CREATE TABLE … LIKE`，与在用表同结构；`migrations/phase*.sql` 与 `core/db.py` **无** 此老表建表）：`ts_code` varchar(12) PRI；`symbol`；`name`；`area`；`industry`；`cnspell`；`market`；`list_status`；`list_date`；`delist_date`；`is_hs`；`act_name`；`act_ent_type`；`updated_at`。代码引用：`migrate_phase1.py` SELECT `ts_code, symbol, name, industry, list_status, list_date, delist_date`；`crawl_kline_stats.py` `ts_code, name` |

### `tushare_trade_cal`

| 项 | 内容 |
|---|---|
| 用途 | Tushare 交易日历兜底（jobs/quality/kline；优先 `core_trade_calendar`） |
| 来源 / 频率 | 历史同步；文档记载 12418 行 |
| 关键字段 | 完整列（归档 dump `tushare_trade_cal_bak_20260819_archived.sql` 的 `CREATE TABLE … LIKE`；`migrations/phase*.sql` 与 `core/db.py` **无** 此老表建表）：`exchange` varchar(8)；`cal_date` date；`is_open` tinyint；`pretrade_date` date；PRI `(exchange, cal_date)`。代码引用：`migrate_phase1.py` `exchange, cal_date, is_open`；`crawl_kline_stats.py` 另读 `pretrade_date`；`jobs/handlers.py` / `quality_runner.py` 读 `cal_date` |

### `yahoo_cdn`

| 项 | 内容 |
|---|---|
| 用途 | Yahoo Finance 行情/缓存 |
| 来源 / 频率 | `yahoo_finance_client.py` 读穿 INSERT |
| 关键字段 | `id`；`symbol`；`range`；`interval`；`data_type`；`payload` JSON；`fetched_at`；`expires_at`。UNIQUE `(symbol, range, interval, data_type)` |

说明：`tushare_sync_progress` 已于 2026-08-20 RENAME 退役并在 08-21 清理 DROP，**不在当前 88 表内**。仓外 `sync_lib.py` 仍可能写原名（retire plan）。

---

# C. `cz_strategy_*_bak_20260820`（7）

用途：cz100 策略历史回测库的 **2026-08-20 备份表**。原名表已 RENAME 退役后被清理；bak 被误 DROP 后从归档恢复。  
来源 / 频率：一次性导入（`cz100/v5/migrate/migrate_to_fin_data.py`）；库内最后再平衡日文档为 `20260209`；**无运行时增量写**。  
字段与原 `cz_strategy_*` 相同（`docs/DATABASE.md` §五）。

### 恢复说明（2026-08-21）

cleanup 误 DROP 后，于 **2026-08-21** 从 `/root/fin_data_archive_20260820/` 对应 dump 恢复（`CREATE TABLE` + 数据导入）。当前库内 7 张 bak 均在；原名 `cz_strategy_*` 与 `*_retired_20260820` 均不存在。

| 表 | dump 文件 | 恢复行数 |
|---|---|---:|
| `cz_strategy_holdings_bak_20260820` | `/root/fin_data_archive_20260820/cz_strategy_holdings_bak_20260820.sql` | 9161 |
| `cz_strategy_index_calendar_bak_20260820` | `/root/fin_data_archive_20260820/cz_strategy_index_calendar_bak_20260820.sql` | 80 |
| `cz_strategy_index_changes_bak_20260820` | `/root/fin_data_archive_20260820/cz_strategy_index_changes_bak_20260820.sql` | 5068 |
| `cz_strategy_period_returns_bak_20260820` | `/root/fin_data_archive_20260820/cz_strategy_period_returns_bak_20260820.sql` | 231 |
| `cz_strategy_risk_state_bak_20260820` | `/root/fin_data_archive_20260820/cz_strategy_risk_state_bak_20260820.sql` | 77 |
| `cz_strategy_stock_returns_bak_20260820` | `/root/fin_data_archive_20260820/cz_strategy_stock_returns_bak_20260820.sql` | 14727 |
| `cz_strategy_versions_bak_20260820` | `/root/fin_data_archive_20260820/cz_strategy_versions_bak_20260820.sql` | 3 |

### `cz_strategy_versions_bak_20260820`

| 项 | 内容 |
|---|---|
| 用途 | 策略元信息备份（v1/v4/v5） |
| dump 行数 | 3 |
| 关键字段 | `version` PK；`description`；`first_rb` / `last_rb`；`n_periods`；`years`；`final_nav`；`cagr`；`max_drawdown`；CSI300/创业板基准指标；`alpha_*`；`sharpe` / `sortino` / `calmar`；`win_rate`；`is_live`；`locked_at` |

### `cz_strategy_period_returns_bak_20260820`

| 项 | 内容 |
|---|---|
| 用途 | 季度调仓收益备份 |
| dump 行数 | 231（3×77） |
| 关键字段 | `version`；`rb_date`；`next_rb`；`n_held`；`ret_strategy` / `ret_csi300` / `ret_chinext`；`nav_*`。PK `(version, rb_date)` |

### `cz_strategy_holdings_bak_20260820`

| 项 | 内容 |
|---|---|
| 用途 | 持仓明细备份（v4/v5；V5 仅 risk_on 期） |
| dump 行数 | 9,161 |
| 关键字段 | `version`；`rb_date`；`ts_code`；`name`；`composite_rank`；`g1`–`g4`；`total_mv`。PK `(version, rb_date, ts_code)` |

### `cz_strategy_risk_state_bak_20260820`

| 项 | 内容 |
|---|---|
| 用途 | V5 风险开关备份 |
| dump 行数 | 77 |
| 关键字段 | `rb_date` PK；`next_rb`；`state`（risk_on/risk_off）；`csi_close`；`sma200`；`mom60d`；`ret_v4` / `ret_v5`；`diff`；`nav_v4` / `nav_v5` |

### `cz_strategy_stock_returns_bak_20260820`

| 项 | 内容 |
|---|---|
| 用途 | 单股期间收益备份 |
| dump 行数 | 14,727 |
| 关键字段 | `version`；`rb_date`；`ts_code`；`ret`。PK `(version, rb_date, ts_code)` |

### `cz_strategy_index_changes_bak_20260820`

| 项 | 内容 |
|---|---|
| 用途 | 980080 指数成分进出日志备份（与策略持仓口径不同） |
| dump 行数 | 5,068 |
| 关键字段 | `change_date`；`ts_code`；`name`；`event`（in/out）；`reason`。PK `(change_date, ts_code)` |

### `cz_strategy_index_calendar_bak_20260820`

| 项 | 内容 |
|---|---|
| 用途 | 指数调整日历 + tier 备份 |
| dump 行数 | 80 |
| 关键字段 | `rb_date` PK；`tier`（live/restated/simulated） |

---

# D. 待补项

**无残留待补项**（2026-08-21 B1 已清零）。

| 原待补 | 结论 |
|---|---|
| `tushare_a_stock_basic` 完整列 | 已据归档 dump `CREATE TABLE` 补全（`phase*.sql` / `core/db.py` 无建表） |
| `tushare_trade_cal` 完整列 | 同上 |
| `core_trade_calendar` 日常增量写 | **读优先，仅 Phase1 迁入** |
| 11 张前缀空表 | **当前无写入路径**（`flow_block_trade` / `flow_hsgt_flow` / `flow_margin` / `flow_sector_daily` / `flow_institutional_holdings` / `flow_macro_indicator` / `fundamental_corporate_governance` / `fundamental_earnings_forecast` / `fundamental_financial_statement` / `text_onepage_cache` / `text_strategy_signal`）。`flow_money_flow` 的历史 XTick 写入任务也已停，见 §A.4 / §K |
| 7 张 `cz_strategy_*_bak` 恢复 | 已补 restore 说明（§C） |

**不在 88 表、勿写入典**：`fundamental_consensus_estimate_history`（见 §E.1）；`tushare_sync_progress`；原名 `cz_strategy_*`；已 DROP 的 54 张退役表。

---

# E. 决策记录

## E.1 `fundamental_consensus_estimate_history`（2026-08-21）

| 项 | 结论 |
|---|---|
| 库内现状 | **fin-data 与源库均不存在**（`db_ref_map` 曾列 `fundamental.consensus_estimate_history`，未迁入；88 表不含） |
| crawl 行为 | `crawl/crawl_aspd_consensus.py`：`table_exists(..., fundamental_consensus_estimate_history)` 为假则 **跳过快照**（`snapshot_history` 打日志后 return 0），只保证当前值写入 `fundamental_consensus_estimate` |
| 默认决策 | **维持现状、不补建** |
| 若要历史快照 | 须由业务方提供 DDL 后再建；禁止在无 DDL 时臆造表结构 |

## E.2 产品档案 `instrument_type`（2026-10-01）

| 项 | 结论 |
|---|---|
| 主表 | `core_instruments` 仍是唯一产品档案。范围：A/HK/US 股票 + ETF + 指数 |
| 新增列 | `instrument_type`（equity/etf/index/other，默认 NULL）、`governance_flag`（默认 active）、`list_board`（可空）。`asset_type` 若缺列则补上，已有细类不覆盖 |
| 不折叠 | `etf_basic` 留作 ETF 卫星。`index_basic` 不落本地表。交易所存量值本轮不改 |
| 分类 | A 股 ETF 用 `etf_basic.ts_code=symbol`；SI / `is_index=1` → index；沪深京港其余 → equity；美股 → other + unclassified。结构损坏标 quarantine。无 DELETE |
| 下一步 | 结构契约见 [`adr/0001-product-master-instrument-type.md`](./adr/0001-product-master-instrument-type.md)。美股重建见 §E.3。A 股日更、ETF 身份对齐、美股 venue 见 §E.4 与 [`adr/0004-a-share-master-and-us-venue.md`](./adr/0004-a-share-master-and-us-venue.md) |

## E.3 美股产品主数据 `us_basic`（2026-10-01）

| 项 | 结论 |
|---|---|
| 镜像表 | `us_basic`。DDL：`migrations/20261001_us_basic.sql`。只新建表，不改 `core_instruments` 列，不 DELETE |
| 来源 | Tushare `us_basic`，`offset` 从 0 分页，页大小 5000（官方单次上限 6000）。`ttl=0` |
| 官方列 | `ts_code,name,enname,classify,list_date,delist_date`。`classify` 文档为 ADR/GDR/EQ/PF，样例还有 EQT |
| 缺口 | 输出没有 `exchange`，也没有 `list_status`（入参文档错拼为 `list_stauts`，任务不用它过滤）。ETF/INDEX 不在枚举里。有退市日才推导 `list_status=D`，否则推导 `L`，暂停上市 P 看不出来。`us_daily_adj` 入参只有 NAS/NYS/OTC。输出列能补 NYSEARCA（`ARC`）。AMEX/BATS/IEX 没有文档短码，行上没命中既有别名就继续空着 |
| 主表回写 | 归一 `symbol=<code>.US`。`us_basic.exchange`，或 `us_daily_adj` 的查询键 NAS/NYS/OTC，或该接口输出列 `exchange`（`ARC`→NYSEARCA，既有别名照收）才写 `exchange`。来源记在 `us_basic.exchange_source`（`us_basic` 或 `us_daily_adj`）。没有 venue 时不填 NASDAQ；碰到旧默认 NASDAQ 则清空。OTC 不升 active |
| active | 仅当粗类是 equity/etf/index、名称非空、`list_status` 为 L/D/P，且 venue 是 NYSE/NASDAQ/AMEX/NYSEARCA/BATS/IEX。OTC 只记录，不升 active。缺 venue 的合格股票是 equity + unclassified |
| 对账 | 完整短页且权威行数 ≥ 1000 时，不在快照里的合格美股改为 `other` + `unclassified`。数字代码、符号对不齐且无法改成 `<code>.US` 的行标 `quarantine`。不删除。未拉全或低于门槛不对账过期行 |
| 任务 | `event_us_basic`，`SOURCE_COMMANDS['us_basic']` → `crawl/crawl_us_basic.py --backfill`。seed 后 `registered + enabled=0`。不写入 `BUILTIN_CRON_TASKS`，避免进程启动把 enabled 覆盖掉 |
| 生产 | 见 [`runbooks/us-product-master.md`](./runbooks/us-product-master.md)。本仓库变更不连生产库 |

## E.4 A 股股票日更与 ETF 身份（2026-10-01）

| 项 | 结论 |
|---|---|
| 股票镜像 | `a_stock_basic`。DDL：`migrations/20261001_a_stock_basic.sql`。不写归档表 `tushare_a_stock_basic`，不 DELETE |
| 股票日更 | `BUILTIN_CRON_TASKS['a_stock_basic']` 工作日 16:10，命令不带 `--backfill`。上市快照不降级 core-only。`event_a_stock_basic` seed 后 `enabled=0` |
| 降级 | 仅手工 `--backfill` 覆盖 L+D+P 且上市行 ≥ 4000 时，缺席股票改为 `unclassified`。`quarantine`、ETF、指数不动 |
| ETF | `etf_basic` 仍是卫星表。`crawl/crawl_etf.py` 默认把沪深京身份 upsert 进主表（`instrument_type=etf`，上市且有名称则 active）。不写跟踪指数。不降级缺席行。`--no-apply-master` 可关 |
| 生产 | 见 [`runbooks/a-share-product-master.md`](./runbooks/a-share-product-master.md) |

## E.5 行情日线（2026-10-01 代码对照）

只记录仓库里的表、源和默认定时。没有查生产行数，也没有改调度。`ops_sync_definitions` 的生产 `enabled` 若曾人工打开，seed 不会把它改回 0。APScheduler 在本仓库 `0=周一`；系统 crontab `1=周一`。时区都是 Asia/Shanghai。

| 家族 | 日落表 | 上游 | 代码里默认会跑的调度 | 不默认跑 / 手工 |
| --- | --- | --- | --- | --- |
| A 股股票 | `market_daily_kline` + `market_daily_basic` + `market_adj_factor`；镜像 `mirror_a_daily` / `mirror_a_daily_basic` / `mirror_adj_factor` | Tushare `daily` / `daily_basic` / `adj_factor`，不复权 | ops incremental 15:10、16:40、22:10（只 `markets=A`，直写主表）；21:00 mirror cron（`FIN_DATA_MIRROR_CRON_ENABLED` 默认 1） | `a_eod_bundle` 21:05，seed `enabled=0` |
| A 股 ETF | `etf_daily`（`ts_code`+`trade_date`）；类型匹配时再写入 `market_daily_kline` | Tushare `fund_daily`。`fund_adj` 只有读接口，这条 cron 不落复权因子 | `cron_tasks.etf_daily` 工作日 16:35，`enabled=1`，`crawl/crawl_etf.py` | `event_etf` seed `enabled=0`，避免和内置任务双跑。`--backfill` 拉近 1 年 |
| 港股股票 | `mirror_hk_daily` + `market_daily_kline` | Tushare `hk_daily`，不复权。`hk_adjfactor` 不在日更 cron | 21:00 mirror cron 含 `hk_daily` | `hk_daily` 定义是周一至周五 **20:20**（`20 20 * * 0-4`），不是旧文档的 21:25；seed 不启用。无 HK 日历时门控 SKIP。ops incremental 无 `ts_codes` 时跳过港股全市场 |
| 港股 ETF / 指数 | 无日线表。只有 `hk_etf_basic` / `hk_index_basic` | 列表任务，不是行情 | 无 | `event_hk_etf_index` 工作日 16:45，seed `enabled=0` |
| 美股股票 / 已在主档的 ETF | `mirror_us_daily` + `market_daily_kline` | Tushare `us_daily` 分页。按标的路径才允许 Yahoo → Google。`us_daily_adj` 用来补 venue，不作为落库的复权 K 线 | 无。21:00 cron 排除 `us_daily` | `us_daily` v2，周二至周六 06:10，seed `enabled=0`。定义没有 blocker，但门控用上游行数减上市 equity，缺口超过 50 就不 PASS。未指定代码的 incremental 跳过全市场 |
| 申万行业 | `mirror_sw_sector_daily`；主档为 SI 且细类 SW_INDEX 时 sink 拆进 `market_daily_kline` 与 `market_daily_basic` | Tushare `sw_daily` | 21:00 mirror cron | `sw_sector` 定义 `readiness=blocked`，adapter 不可执行 |
| A 股指数 | 无全市场指数日线主表。8 个指数估值在 `index_valuation_daily` | `index_daily` 走在线路由；估值用 `index_dailybasic` | `a_share_market_snapshot` 收盘任务里的步骤 C | — |
| 债券 ETF | `bond_etf_daily`（TLT/IEF/SHY/HYG/LQD） | 债券 crawl，不是 `fund_daily` | `bond_daily` 工作日 08:40 | 与股票 ETF 主表不是同一条链路 |

关联键：主表 `instrument_id` = `core_instruments.id`。归一码 `600000.SH` / `00700.HK` / `AAPL.US`；美股打 Tushare 时去掉 `.US`。价格行没有货币列，主档货币按市场写 CNY/HKD/USD（港股 ETF 可带来上游 `curr_type`），日线管道不做换汇。

质量巡检 23:30 的 coverage 只数沪深京、`list_status=L`、粗类 equity。ETF、港股、美股不在这个覆盖率里。freshness 用整张 `market_daily_kline` 的 `MAX(trade_date)` 对上海日历，不能单独证明某一个市场已齐。

---

# F. 贵金属 gold_*（3，2026-08-21 新增）

> 专题文档（采集链路 / 端点 / 口径 / 已知限制）：[`GOLD_PM.md`](./GOLD_PM.md)。

### `gold_pm_daily_snapshot`

| 项 | 内容 |
|---|---|
| 用途 | 贵金属每日快照：GLD/SLV 持仓吨数+变化、DXY、沪金/沪银仓单、CFTC 净多 |
| 来源 / 频率 | `crawl/crawl_gold_pm.py` 工作日 8:40（cron_tasks id=33）；幂等 upsert |
| 关键字段 | `trade_date` DATE PK；`gld_tons`/`gld_tons_chg`；`slv_tons`/`slv_tons_chg`；`dxy`/`dxy_pct_chg`；`au_wh_kg`/`au_wh_chg_kg`；`ag_wh_kg`/`ag_wh_chg_kg`；`cftc_gold_net`/`cftc_as_of`；`collected_at`/`source` |

### `gold_etf_holdings_history`

| 项 | 内容 |
|---|---|
| 用途 | GLD/SLV ETF 持仓逐日历史（GLD 全量 5471 行回填，SLV 2026-08-21 起追加） |
| 来源 / 频率 | 同上；GLD=SPDR historical-archive xlsx，SLV=iShares SSR |
| 关键字段 | `trade_date`+`product` 复合 PK；`tons`/`change_tons`；`ounces`/`nav_usd`（GLD 有，SLV 无）；`source` |

### `gold_cot_weekly`

| 项 | 内容 |
|---|---|
| 用途 | COMEX 金 CFTC COT 周持仓历史（Socrata 回填 155 行），支撑 gold-context 分位/周变 |
| 来源 / 频率 | Socrata 公开 API；crawl_gold_pm.py 每日增量；周频数据 |
| 关键字段 | `report_date` DATE PK；`noncomm_long`/`noncomm_short`/`noncomm_net`；`open_interest`；`net_pct_in_window`/`weekly_net_change`；`window_samples`；`updated_at` |

---

# G. 债券 bond_*（5，2026-08-22）

> 专题文档（采集链路 / 端点 / 口径 / 已知限制）：[`BOND_PM.md`](./BOND_PM.md)。
> 中债 `cn_*` 口径为**官网到期**；读取端 cn 走 `bond_curve_daily`，不再读快照 cn 列。

### `bond_daily_snapshot`

| 项 | 内容 |
|---|---|
| 用途 | 债券每日快照：中债到期 5 期限（仅历史兼容）、美债 / TIPS、DR007 / 政策利率、Shibor / LPR、国债期货、DXY、中美 10Y 利差 |
| 来源 / 频率 | `crawl/crawl_bond_daily.py` 工作日 8:40（cron_tasks source_id=`bond_daily`）；幂等 upsert；官网成功 source=中债官网-到期 |
| 关键字段 | `trade_date` DATE PK；`cn_1y`/`cn_2y`/`cn_5y`/`cn_10y`/`cn_30y`（到期，读路径不用）；`us_y2`/`us_y5`/`us_y10`/`us_y30`/`us_tips_10y`；`dr007`/`policy_rate`/`drift_bp`；`shibor_on`/`shibor_3m`；`lpr_1y`/`lpr_5y`；`fut_t`/`fut_tf`/`fut_ts`；`dxy`；`cn_us_spread`；`collected_at`/`source` |

### `bond_curve_daily`

| 项 | 内容 |
|---|---|
| 用途 | 收益率曲线历史：中债到期 5 期限 + 宽表信用单期限 + 美债 11 期限 + TIPS 10Y；overview/curve/spreads 的 cn 主读表 |
| 来源 / 频率 | `crawl_bond_daily` 每日与快照同事务写入（官网到期覆盖）；`backfill_cn_curve.py` 国债到期回填 |
| 关键字段 | `trade_date` DATE PK；`cn_1y`/`cn_2y`/`cn_5y`/`cn_10y`/`cn_30y`；`cn_cdb_10y`/`cn_mtn_aaa_10y`/`cn_mtn_aaplus_5y`/`cn_mtn_aa_5y`；`us_*`；`us_tips_10y`；`collected_at`/`source` |

### `bond_curve_credit`

| 项 | 内容 |
|---|---|
| 用途 | 信用债全期限长表（国开 / 中票 AAA/AA+/AA / 城投 AAA） |
| 来源 / 频率 | `crawl_bond_daily` 调中债官网 5 曲线；`backfill_bond_credit.py` 近 30 交易日 xlsx |
| 关键字段 | PK(`trade_date`,`curve_type`,`term`)；`yield_val`；`source` 默认中债官网-到期 |

### `bond_macro_daily`

| 项 | 内容 |
|---|---|
| 用途 | 宏观日表：问财成功值落库；`bond-macro-ext` 额度受限时读库优先 |
| 来源 / 频率 | `crawl_bond_daily` 调 `/composite/bond-macro-ext`，只写成功值；不假装历史回填 |
| 关键字段 | PK(`trade_date`,`indicator`)；`indicator`∈cpi/ppi/iavg/retail/fai/m1/loan；`value`/`unit`/`source` |

### `bond_etf_daily`

| 项 | 内容 |
|---|---|
| 用途 | 债券 ETF 日线（TLT/IEF/SHY/HYG/LQD），解决 yfinance 限频时走势不可用 |
| 来源 / 频率 | `crawl_bond_daily` 每日写入 overview etf[]；回填走 `/web/history`（days 上限 365） |
| 关键字段 | `trade_date`+`symbol` 复合 PK；`close`；`change_pct` |

---

# H. 实时报价缓存 `realtime_quote_cache`（1，2026-08-22 新增）

> 三级降级末档（实时 A → 实时 B → **DB 缓存**），确保页面有数据。
> 读写辅助：`core/quote_cache.py`（`cache_quote` / `read_quote_cache`；写失败仅日志不阻塞）。

### `realtime_quote_cache`

| 项 | 内容 |
|---|---|
| 用途 | 实时报价 DB 缓存：贵金属矿股（GDX/GDXJ/SIL/SILJ）+ 债券 ETF（TLT/IEF/SHY/HYG/LQD）+ USDCNY/DXY；任一实时源成功即落库，全源失败时读此表兜底（source 标 `db_cache:<原源>` + fetched_at，不伪装新鲜） |
| 来源 / 频率 | `gold_cross_ratios._fetch_yf_quote_uncapped` / `gold_miner_spread` / `bond_market._etf_quote`、`_fx_block` 成功时 upsert；读取无 TTL（兜底语义） |
| 关键字段 | `symbol` VARCHAR(24) PK（GDX / TLT / USDCNY / DXY 等原文大写）；`price` DECIMAL(12,4)；`change_pct` DECIMAL(8,4)；`currency` 默认 USD；`source`（yahoo/tencent/gold-extra/db_cache:*）；`fetched_at` DATETIME；`note` |

---

# I. 基金市场看板（2026-08-22）

### `fund_market_snapshot`

| 项 | 内容 |
|---|---|
| 用途 | 基金市场看板 **13** 端点预聚合 JSON（`endpoint` 键扩展）；读链 = 内存 30min → 当日快照 → ifund 实时。**AI 选基**（`POST /fund-market-ai-pick`）不写本表，实时读 ifund |
| 来源 / 频率 | `crawl/crawl_fund_market.py` 工作日 08:42（cron_tasks `fund_market_snapshot`，`42 8 * * 0-4`）；端点 miss 时实时回写（失败仅日志） |
| 关键字段 | `id` PK；`snap_date` DATE；`endpoint` VARCHAR(32)：阶段 1 `overview/types/performance/etf/flows` + 阶段 2 `companies/holdings/style/managers/report` + 阶段 3 `ai_themes/ai_herding/daily_brief`；`payload` JSON；`fetched_at` DATETIME。唯一键 `(snap_date, endpoint)` |

### `ai_pick_feedback`

| 项 | 内容 |
|---|---|
| 用途 | AI 选基用户反馈（👍 like / 👎 dislike / 换一批 reshuffle）。供后续分析，不参与打分。写 **fin-data 自有库**，**不写 ifund** |
| 来源 / 频率 | 前端点击 → `POST /api/v1/composite/fund-market-ai-feedback` → `insert_ai_pick_feedback`（`asyncio.to_thread` + 同步提交）。无鉴权（内网 dashboard） |
| 关键字段 | `id` BIGINT AUTO_INCREMENT PK；`q` VARCHAR(200)；`constraints` JSON；`candidates_top` JSON（top5 `code`+`score`）；`action` VARCHAR(16)（like\|dislike\|reshuffle）；`fund_code` VARCHAR(10) NULL（like/dislike 时指定）；`picked_at` DATETIME；`created_at` DATETIME 默认 now。索引：`INDEX(q)`、`INDEX(picked_at)` |

详见 [`FUND_PM.md`](./FUND_PM.md)。勿把 ifund `funds` / `fund_details` 写入本典（库不在 fin-data MySQL）。

---

# J. A 股市场看板（2026-08-24）

读链（`composite_routes/a_share_market_dashboard.py` `_cached_endpoint`）：

1. **盘中**（`intraday=True` 且周一至五 09:15–16:15，`BJ_TZ`）：进程内短 TTL → 跳过快照、不回写。
2. **盘后 / 非 intraday**：进程内 30min → 当日 `a_share_market_snapshot`（`snapshot_usable`）→ miss 则实时聚合。
3. **`?stage=preview|evening`**（仅 `/a-share-ai-daily-brief`）：先读独立 key `ai_daily_brief_preview` / `ai_daily_brief_evening`；未生成回退收盘 `ai_daily_brief` 并 note。
4. **degraded**：`ai_daily_brief*` payload 若 `degraded=true`（LLM 摘要降级），`snapshot_usable` 判不可用，不复用该快照。
5. **探针防回写**：请求带 `probe=1` / `X-FinProbe` / `X-Fin-Data-Probe` 时 `_should_write_snapshot=false`，health_probe miss 不得回写收盘快照。
6. **时区**：`as_of` / `_fmt_fetched` / `now_iso` 一律 `+08:00`（`BJ_TZ`），例如 `2026-08-24 16:30:00+08:00`。
7. **读写分离**：`upsert_snapshot` 白名单=`ENDPOINTS`（收盘 15 key，不含 preview/evening）；`read_snapshot` / `read_latest_snapshot` 白名单=`SNAPSHOT_READ_KEYS`=`ENDPOINTS + BRIEF_SNAPSHOT_KEYS`，放行 `ai_daily_brief_preview` / `ai_daily_brief_evening`。preview/evening 由 crawl `_upsert_named_snapshot` 写入，不走 `upsert_snapshot`。

### `a_share_market_snapshot`

| 项 | 内容 |
|---|---|
| 用途 | A 股市场看板 **15+2** key 预聚合 JSON。收盘 15 键 + 日报独立 key `ai_daily_brief_preview` / `ai_daily_brief_evening`（不进 close 白名单，读链走 `SNAPSHOT_READ_KEYS`） |
| 来源 / 频率 | `crawl/crawl_a_share.py --stage`：preview 工作日 09:05（`a_share_market_preview`，`5 9 * * 0-4`，只写 `ai_daily_brief_preview`）；close 16:30 **`--force`**（`a_share_market_snapshot`，`30 16 * * 0-4`，覆盖 15 端点，避免午夜占位/探针脏行）；evening 20:35（`a_share_market_evening`，`35 20 * * 0-4`，只写 `ai_daily_brief_evening` + 幂等刷新 B/C）。盘后 miss 回写：非探针且非盘中；失败仅日志 |
| 关键字段 | `id` PK；`snap_date` VARCHAR(10)；`endpoint` VARCHAR(40)：收盘 15 = `overview/indices/sectors/flows/sentiment/news/screener/dragon_tiger/valuation_risk/supply_demand/insights` + `ai_daily_brief/ai_limit_review/ai_rotation_map/ai_sentiment_cycle`；+2 = `ai_daily_brief_preview/ai_daily_brief_evening`。`payload` JSON（日报含 `stage`/`generated_at`/`title`/`degraded`）；`fetched_at` DATETIME。唯一键 `(snap_date, endpoint)` |

### `a_share_breadth_daily`

| 项 | 内容 |
|---|---|
| 用途 | A 股每日一行宽度：涨跌家数 / 成交额（亿）/ 站上 MA20 比例 / 20·60·250 日新高新低 / 破净与低价股家数。历史累积供趋势与 20 日均量 |
| 来源 / 频率 | crawl 步骤 A：tushare `daily` 聚合 up/down/flat/amount + 选股通涨跌停家数；步骤 B：`market_daily_kline` 窗口聚合 + `market_daily_basic` 破净/低价（不在端点算）。close 用 `last_completed_trade_date`（15:00 后=当日），避免 `resolve_trade_date` 钉在宽度表旧行。步骤 B **幂等**：10 列已齐且非 `--force` 则跳过。同 `trade_date` 合并 upsert |
| 关键字段 | `trade_date` VARCHAR(10) PK；`up_count`/`down_count`/`flat_count`；`limit_up`/`limit_down`；`amount_total` DECIMAL 亿；`breadth20` DECIMAL(6,4)；`new_high20`/`new_low20`/`new_high60`/`new_low60`/`new_high250`/`new_low250`；`pb_below1` 破净家数（PB>0 且 PB<1）；`low_price3` 收盘<3 元家数；`low_price5` 收盘<5 元家数（收盘来自同日 `market_daily_kline`）；`updated_at` |

### `index_valuation_daily`

| 项 | 内容 |
|---|---|
| 用途 | 8 宽基（上证/深成/创业板/科创50/沪深300/中证500/中证1000/上证50）近 3 年估值日线，供 PE/PB 分位 |
| 来源 / 频率 | crawl 步骤 C：tushare `index_dailybasic`。首跑 `start=20230822`，后续近 14 日增量 upsert |
| 关键字段 | `ts_code` VARCHAR(12)；`trade_date` VARCHAR(10)；`pe`/`pe_ttm`/`pb`；`total_mv`（万元，tushare 原口径）；`turnover_rate`；`updated_at`。唯一键 `(ts_code, trade_date)` |

详见 [`A_SHARE_PM.md`](./A_SHARE_PM.md)。

---

# K. XTick 历史表（2026-08-23 接入，2026-09-04 停采）

5 张新表 + 复用 `flow_money_flow`。所有相关 cron 均为 `enabled=0`，采集脚本硬停；以下调度仅记录历史配置。DDL：`migrations/20260823_xtick_high_freq.sql`。

| 表 | 用途 | cron（默认 enabled=0） |
|---|---|---|
| `market_minute_kline` | 1 分钟 K | `xtick_minute1m` `40 15 * * 0-4` |
| `market_auction_detail` | 集合竞价逐笔 | `xtick_auction` `26 9 * * 0-4` |
| `market_limit_board_daily` | 涨跌停/炸板 | `xtick_limitboard` `*/5 9-11,13-14 * * 0-4` |
| `market_auction_emotion_daily` | 打板情绪 | `xtick_emotion` `*/5 9-11,13-14 * * 0-4` |
| `text_news_multi_source` | 多源新闻 | `xtick_news` `*/10 9-15 * * 0-4` |
| `flow_money_flow`（复用） | 个股资金流 | `xtick_moneyflow` `40 15 * * 0-4` |

字段细节见 §A.2 / §A.4 / §A.5 对应条目。数据不再更新；`market_minute_kline` 的 2026-09-04 数据可能不完整。

**2026-08-23 晚间追加**（白银档对齐后新增 5 表）：

| 表 | 用途 | cron |
|---|---|---|
| `market_amount_stat` | 全市场成交额/涨跌家数（/doc/order/amount） | `xtick_amount`（已停） |
| `fundamental_shareholder_count` | 股东户数（/doc/holdernum） | `xtick_fundamental`（已停） |
| `fundamental_top_holder` | 十大股东（/doc/topholder） | 同上 |
| `fundamental_top_flow_holder` | 十大流通股东（/doc/topflowholder） | 同上 |
| `fundamental_share_capital` | 股本表（/doc/capital） | 同上 |

DDL：`migrations/20260823_xtick_amount_stat.sql`、`migrations/20260823_xtick_fundamental.sql`。
历史接入背景：当时计划以部分行情/财务接口补齐分钟与股东数据。当前不再把 XTick 列为可用源；兼容读穿端点失败时返回结构化 503。
