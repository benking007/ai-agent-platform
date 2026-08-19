# fin-data API 端点 → 读表总表与老表残留（2026-08-19）

扫描范围：`routes/` `composite_routes/` `onepage/` `strategies/` `sentiment/` `industry_leaders/` `us_backtest/` `decision_model/`。
AST 抽出 FastAPI 端点 **302** 个；函数内 SQL + 已知 db 函数映射。Tushare / realtime / onepage 大量端点走上游或 `data_mirror`，函数体无直接 SQL，下表按**族**归并。

读路径状态：
- **新优先+回退**：新表有数据则用新表，空/失败回退老表
- **仍读老表**：本轮未切，或业务表无对应新库
- **本轮已切**：红K `market.kline_stats` / `market.hk_kline_stats`

---

## 1. 端点族 → 读表

| 端点族 | 代表路径 | 读表 | 库 | 备注 |
|--------|----------|------|----|------|
| 红K | `/api/v1/kline/top` `/stock/{code}` `/summary` `/dates`；sources `kline_stats` | `market.kline_stats` → 老 `kline_stats` | **本轮已切** | dashboard 总览/策略用 |
| 快讯 | `/flash*` `/api/v1/sources/ths_flash/*` | `text.news_flash` → `ths_flash` | 新优先+回退 | 已切（4ec9f4e） |
| 题材 | `/api/v1/sources/yp_topic/*` | `flow.concept_topic`+`topic_stocks` → `yp_topic_*` | 新优先+回退 | 已切 |
| 选股通 | `/api/v1/sources/xuangubao_pool/*` | `flow.stock_pool` → `xuangubao_pool` | 新优先+回退 | 已切 |
| 龙虎榜 | `/api/v1/sources/eastmoney_org_trade/*` | `flow.dragon_tiger` → `eastmoney_org_trade` | 新优先+回退 | 已切 |
| 异动解读 | `/api/v1/sources/emo_mover_interpret/*` | `text.opinion` → `emo_mover_interpret` | 新优先+回退（覆盖断崖回退） | 新表远少于老表 |
| 人气 | `/api/v1/sources/sentiment_popular/*` | `flow.popularity` → `sentiment_popular` | 新优先+回退 | 已切 |
| 情绪 | `/api/v1/sentiment/*` | `flow.sentiment` → `sentiment_cache` | 新优先+回退 | 已切 |
| 日线内部 | db `list_daily_kline_*` / topic 资金项 | `market.daily_kline` → `daily_kline` | 新优先+回退 | 28bba12 |
| health | `/health` `/health/dashboard` | 新 `text.news_flash` / `flow.concept_topic` / `flow.stock_pool` / `flow.dragon_tiger` / `text.opinion`+老表双表 / `flow.popularity` + 红K 新表；`cron_tasks`/`cron_logs` | **本轮 sources 新鲜度已切新+回退** | dashboard 运维 |
| jobs/quality | `/api/v1/jobs/*` `/api/v1/quality/*` | `ops.*` | 新库 | 已切 |
| cron | `/api/v1/cron/*` | `cron_tasks` `cron_logs` | **仍读老表** | 调度元数据 |
| paper-trade | `/api/v1/paper-trade/*` | `paper_*`；日历 `market_calendar`(0行) / `tushare_trade_cal`/`core.trade_calendar` | **仍读老表** | 模拟盘 |
| redk-monitor | `/api/v1/redk-short-wave/*` | `paper_*` `cron_*`；最新日 `market.kline_stats`→老表 | 混合 | 本轮红K 日切新 |
| industry-leaders | `/api/v1/industry-leaders/*` | `industry_categories` `industry_leaders` `industry_leader_history`；导入读 kline/sources | **仍读老表** | 运营池 |
| 策略 | `/api/v1/strategies*` | 组合 sources + `list_kline_stats_by_date` | 红K 随 db 切新 | 观察池 |
| 题材评分写回 | （非独立 HTTP，策略/内部） | **写** `flow.concept_topic.score`（无行跳过打日志；失败不影响排序） | **本轮已切新表** | 读路径已是 concept_topic |
| us-temperature | `/api/v1/composite/us-temperature/*` | `us_temperature_snapshots` `us_breadth_snapshots` `us_pe_percentile` `us_vix_percentile` `index_valuation_danjuan` | **仍读老表** | 美股温度 |
| us-backtest | `/api/v1/us-backtest/*` | `data_mirror` → `mirror_us_daily` 等 | **仍读老镜像** | 无独立 us_* 温度表依赖 |
| Tushare quote | `/api/v1/tushare/stock/daily` `/adj-factor` `/daily-basic`；hk/us/fund/index/fina 镜像路径 | `mirror_a_daily` `mirror_adj_factor` `mirror_a_daily_basic` `mirror_hk_daily` `mirror_us_daily` `mirror_fund_nav` `mirror_sw_sector_daily` `mirror_*_fina_indicator` | **仍读老镜像** | 读穿+补齐 |
| Tushare 其它 | 宏/利率/期货期权/转债/ETF 基础等 ~150 端点 | 上游 Tushare，无本地老业务表 | 外部 | 非下线范围 |
| realtime | `/api/v1/realtime/*` | 腾讯/东财实时，不落老库 | 外部 | |
| onepage / composite dossier | `/onepage/*` `/api/v1/composite/*` | 实时+Tushare+文件缓存；信号卡可读 kline_stats | 混合 | 红K 信号随 db 切 |
| Finnhub / web-quote | `/api/v1/finnhub/*` `/api/v1/web-quote/*` | 外部 | 外部 | |
| decision | `/api/v1/decision/*` | `list_kline_stats_by_date` + realtime | 红K 随 db 切新 | |

---

## 2. 仍读老表残留清单（逐项）

| # | 端点/模块 | 老表 | 行数 | dashboard | 新表可承接 | 难度 | 建议 |
|---|-----------|------|------|-----------|------------|------|------|
| 1 | `/api/v1/kline/*`、sources `kline_stats`、策略/decision | `kline_stats` | 165894 | 是（总览/策略） | `market.kline_stats` | 低 | **本轮已切**（新优先+回退） |
| 2 | `/health/dashboard` 港股红K 新鲜度 | `hk_kline_stats` | 58652 | 运维页 | `market.hk_kline_stats` | 低 | **本轮已切**（新优先+回退） |
| 3 | `topic_ranking` 写回评分 | `yp_topic_daily` | 12209 | 间接（题材排序） | `flow.concept_topic.score` | 中 | **本轮已切**：按 (source,date,plate_code) UPDATE 新表；无行跳过打日志 |
| 4 | health 新鲜度（快讯/题材/池/龙虎/异动/人气） | `ths_flash` `yp_topic_daily` `xuangubao_pool` `eastmoney_org_trade` `emo_mover_interpret` `sentiment_popular` | 见上 | 运维页 | 对应 `text.*`/`flow.*` | 低 | **本轮已切**（emo 双表取最新，新表不齐标注 `new_incomplete`） |
| 5 | `/api/v1/paper-trade/*`、redk-monitor | `paper_*`（5） | 32/66/3/32/21 | 模拟盘页 | 无 | — | **保留**（业务表，非行情新库） |
| 6 | `/api/v1/paper-trade/calendar` | `market_calendar` | 0 | 否 | `core.trade_calendar` | 低 | 保留空表或改读新日历；实际已有日历兜底 |
| 7 | `/api/v1/industry-leaders/*`、策略龙头 | `industry_*`（3） | 507/5655/215424 | 龙头页 | 无对应新业务表 | 高 | **保留** |
| 8 | `/api/v1/composite/us-temperature/*` | `us_*` + `index_valuation_danjuan` | 19/16/2/15/2 | 美股温度 | 无 | — | **保留** |
| 9 | Tushare quote / us-backtest / data_mirror | `mirror_*`（10） | 35万+… | 查询页 | `market.daily_*` 部分齐 | 高 | **保留**；红K 计算仍读 `mirror_a_daily` |
| 10 | `/api/v1/cron/*`、health cron、redk 启停 | `cron_tasks` `cron_logs` | 25/7376 | 任务页部分已 ops | 与 `ops.jobs` 并行 | 中 | **保留**（调度元数据；勿与 jobs 混切） |
| 11 | jobs/quality 日历兜底 | `tushare_trade_cal` | 12418 | 否 | `core.trade_calendar` 已优先 | 低 | 已优先新表，老表仅兜底 |
| 12 | sources emo（历史） | `emo_mover_interpret` | 413264 | 搜索 | `text.opinion` 仅 ~3k | 高 | **保留回退**；先补齐再去掉老读 |

**本轮不处理（明确排除）**：`cz_strategy_*`（API 无读）、`yahoo_cdn`、`tushare_sync_progress`、`tushare_a_stock_basic`。禁止 DROP/ALTER 老表。

---

## 3. 红K 承接摘要

- 新表：`market.kline_stats` UNIQUE(`instrument_id`,`trade_date`) + INDEX(`trade_date`)；港股独立表 `market.hk_kline_stats`（老表无量能/自然红K 列）。
- 列映射：`date`→`trade_date`，`ts_code`→`instrument_id`（经 `core.instruments`），统计列全量保留；API 响应仍输出 `date/ts_code/code/name`。
- 读：`core/new_read.py` + `db.py` / `kline_routes` / health / redk-monitor 新优先+回退。
- 写：`crawl_kline_stats` / `crawl_hk_kline_stats` 老表提交后 `dual_write`（`FIN_DATA_DUAL_WRITE`）。
- 迁移：`scripts/migrate_phase3_kline.py` 幂等 upsert。
- 行数：A 股 165894=165894（skip 0）；港股 58652=58652（skip 0）；最新日均 2026-08-18。
- 验证：`/api/v1/kline/top|stock|summary|dates` 200 非空；health 新鲜度已扫 `market.kline_stats`；`crawl_kline_stats.py --date 20260818` 双写 5539 行，新表 `created_at` 更新为 17:48:43。
