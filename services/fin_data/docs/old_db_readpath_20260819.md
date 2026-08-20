# fin-data 老库读取链路与下线建议（2026-08-19）

> **现行单库架构见 [`ARCHITECTURE.md`](./ARCHITECTURE.md)。本文为 2026-08-19 切读记录，保留原样。**

分析范围：`routes/` `composite_routes/` `onepage/` `strategies/` `sentiment/` `industry_leaders/` + `core/db.py` `services/` `data_mirror/`。
老库 = 默认 schema `fin-data` 平铺 48 张表（不含 `_bak_20260819`）。
新库 = `core` 5 / `market` 3 / `fundamental` 6 / `flow` 13 / `text` 6 / `ops` 6。

## 1. 老表读取映射

| 老表 | 读取模块 / 路由 | 状态 |
|------|-----------------|------|
| daily_kline | `core/db.py` 日线查询；`services/topic_ranking.py` 题材评分；`crawl/crawl_kline_stats.py` 兜底 | **在用→已切优先读 `market.daily_kline`**（老表最新仅 2026-07-27） |
| yp_topic_daily | `core/db.py` → `/api/v1/sources/yp_topic/*`、`/flash` 同源包装；`topic_ranking.py` | 在用（新表 `flow.concept_topic` 行数齐，但缺 market/theme_date/raw_json，**未切**） |
| yp_topic_stocks | `core/db.py`、`topic_ranking.py` | 在用（新表无 stock_code/name/raw_json，**未切**） |
| ths_flash | `core/db.py` → `/flash*`、`/api/v1/sources/ths_flash/*` | 在用（`text.news_flash` 2637 vs 2648，列不同，**未切**） |
| xuangubao_pool | `core/db.py` → sources | 在用（`flow.stock_pool` 行数齐但 instrument_id 模型不同） |
| eastmoney_org_trade | `core/db.py` → sources | 在用（`flow.dragon_tiger` 已迁，列/主键不同） |
| emo_mover_interpret | `core/db.py` → sources | 在用（`text.opinion` 仅 3370 vs 老表 41 万，**数据不齐**） |
| sentiment_popular | `core/db.py` → sources | 在用（`flow.popularity` 已迁） |
| sentiment_cache | `core/db.py` → `/api/v1/sentiment/*` | 在用（`flow.sentiment` 240 vs 242） |
| kline_stats | `routes/kline_routes.py` `/api/v1/kline/*`；`redk_monitor_routes`；dashboard 红K | **本轮已切优先读 `market.kline_stats`**（165894=165894，回退老表） |
| hk_kline_stats | `health_routes` 新鲜度；crawl 写入 | **本轮已切优先读 `market.hk_kline_stats`**（58652=58652） |
| mirror_a_daily / mirror_a_daily_basic / mirror_adj_factor / mirror_hk_daily / mirror_us_daily / mirror_fund_nav / mirror_sw_sector_daily / mirror_hk_fina_indicator / mirror_us_fina_indicator / mirror_a_fina_indicator | `data_mirror` 读穿缓存；Tushare `/quote/daily` 等；`crawl_kline_stats` 读 `mirror_a_daily` | 在用（行情 API 走镜像，不是老 `daily_kline`） |
| tushare_trade_cal | `jobs/handlers.py`、`quality/quality_runner.py` 日历兜底；`crawl_kline_stats` | 在用（优先已读 `core.trade_calendar`） |
| tushare_a_stock_basic | 仅 crawl/migrate 历史；API **无读** | 无读（`core.instruments` 已承接） |
| market_calendar | `paper_trade*`（0 行） | 在用但空，实际靠 tushare_trade_cal / 新日历 |
| industry_categories / industry_leaders / industry_leader_history | `industry_leaders/*`、`/api/v1/industry-leaders/*`、策略 | 在用（运营表，无对应新业务表） |
| paper_*（5） | `/api/v1/paper-trade/*`、redk monitor | 在用（模拟盘，非行情新库） |
| cron_tasks / cron_logs | scheduler、health、redk monitor | 在用（调度元数据） |
| us_temperature_snapshots / us_breadth_snapshots / us_pe_percentile / us_vix_percentile / index_valuation_danjuan | `composite_routes/us_temperature.py` | 在用 |
| cz_strategy_*（7） | API 目录无引用 | **无读**（cz 回测库，技能另入口） |
| yahoo_cdn | 脚本 init | **无读** |
| tushare_sync_progress | 无 API 读 | **无读** |

## 2. 老定时任务处置

备份：`/tmp/cron_tasks_backup_1787129812.sql`、`/tmp/crontab_before_1787129804.bak`。

| 任务 | 写哪 | 处置 |
|------|------|------|
| cron_tasks ths_flash `*/10` | 老 `ths_flash` | **保留**（API 仍读老表；新 `text.news_flash` 无增量写入） |
| yp_topic `*/15` | 老 `yp_topic_*` | **保留** |
| xuangubao_pool `*/19` | 老 `xuangubao_pool` | **保留** |
| eastmoney_org_trade `*/25` | 老 `eastmoney_org_trade` | **保留** |
| emo_mover_interpret `*/8` | 老 `emo_mover_interpret` | **保留** |
| sentiment_popular `*/30` | 老 `sentiment_popular` | **保留** |
| sentiment_analysis 盘中 | 老 `sentiment_cache` | **保留** |
| kline_stats 16:10 | 老 `kline_stats` + 双写 `market.kline_stats`；计算读 `mirror_a_daily` | **保留双写** |
| hk_kline_stats 16:20 | 老 `hk_kline_stats` + 双写 `market.hk_kline_stats` | **保留双写** |
| industry_leaders_* | 老龙头表 | **保留** |
| cleanup_tables 03:00 | 按 cleanup_config 清老表过期行 | **保留** |
| red_k_pick | — | 已 enabled=0 |
| reversal_pick_v2 / redk_* / health_probe* / yahoo_preheat / us_temperature / danjuan | 策略/探针/美股温度，不写行情老表 | **保留** |
| ST portfolio/morning | — | 已 enabled=0 |
| 系统 crontab 9–16 同批 crawl_* | 与 cron_tasks **重复写老表** | **保留**（fin-data 挂了仍能采；不是新库承接） |
| crontab kline_stats / hk_kline_stats / health_probe | 同上重复 | **保留** |
| crontab 黄金/iFund/Yahoo fallback | 非老库下线范围 | **保留** |
| scheduler `ops_incremental_daily` 15:10/16:40/22:10 | **新** `market.daily_kline` | **已承接**老 daily_kline 增量（老表无独立增量 cron） |
| scheduler `ops_quality_daily_check` 23:30 | `ops.quality_*` | 新库任务，保留 |
| scheduler `data_mirror_daily_refresh` 21:00 | 老 `mirror_*` | **保留**（Tushare quote 读穿 + 红K 计算源） |

本次**未停用**任何 enabled=1 任务：会被新库增量承接的「老 daily_kline 独立 cron」并不存在；其余写老表任务 API 仍在读。

## 3. 新库承接对照

| 新表 | 替代老表 | 行数（约/精确） | 可切 API？ |
|------|----------|-----------------|------------|
| core.instruments | tushare_a_stock_basic + hk/us basic | 35407 vs 5837 | 标的主数据已齐；API 尚未切 |
| core.trade_calendar | tushare_trade_cal | 12418=12418 | jobs/quality 已优先新表 |
| core.exchanges / industry_classification / instrument_industry_map | （新建/迁行业） | 有数据 | 无旧平铺等价 API |
| market.daily_kline | daily_kline（+部分 mirror_a/hk/us） | **440486 / 最新 2026-08-19** vs 老 373286 / **2026-07-27** | **本轮已切读** |
| market.daily_basic / adj_factor | mirror_a_daily_basic / mirror_adj_factor | 已齐 | Tushare 仍走 data_mirror |
| fundamental.fina_indicator | mirror_*_fina_indicator | 6714 | 其余 5 张 fundamental **空** |
| flow.concept_topic / topic_stocks | yp_topic_* | 行数齐 | 列不兼容，待切 |
| flow.stock_pool / dragon_tiger / popularity / sentiment | xuangubao / org_trade / popular / sentiment_cache | 行数近齐 | 列不兼容，待切 |
| flow.money_flow/margin/hsgt/block_trade/sector_daily/institutional_holdings/macro | 无老表或未迁 | **空** | 不可切 |
| text.news_flash | ths_flash | 2637 vs 2648 | 近齐，列不同 |
| text.opinion | emo_mover_interpret | **3370 vs 41万** | 不可切 |
| text.research/announcement/onepage_cache/strategy_signal | 无老表 | 空 | — |
| ops.* | 无老表 | 任务引擎已用 | dashboard 任务页已新库 |

## 4. 实施动作

1. 备份 cron_tasks / crontab（见上路径）。**未改 enabled、未改 crontab。**
2. 切读示范（新表优先，失败/空回退老表）：
   - `core/db.py`：`list_daily_kline_dates` / `get_daily_kline_by_code` / `count_daily_kline_by_date` → `market.daily_kline` JOIN `core.instruments`
   - `services/topic_ranking.py`：`_load_daily_kline` 同上（题材评分资金项用新日线）
   - `routes/health_routes.py`：健康检查 `daily_kline` 从 `mirror_a_daily` → `market.daily_kline`
3. `systemctl restart fin-data` + `/health` + 抽查 API。

## 5. 老库下线建议

**可归档（先 RENAME/_bak，禁止 DROP）**

- 全部 `*_bak_20260819`：**本轮已 RENAME → `*_bak_20260819_archived`**（禁止 DROP；mysqldump 不可用，DDL 落 `/tmp/archive_backup_*` + CREATE TABLE LIKE `_copy`）
- `tushare_a_stock_basic`：API 无读，主数据在 `core.instruments`（先确认 crawl_kline_stats 人名映射改读新表）
- `yahoo_cdn`：**未归档** — `clients/yahoo_finance_client.py` 仍 SELECT/INSERT 缓存
- `tushare_sync_progress`：**未归档** — `~/.claude/bgjobs/scripts/tushare_sync/sync_lib.py` 仍读进度
- `cz_strategy_*`：**未归档** — cz 技能 / migrate / portfolio-tracker 仍直连 7 张表
- 老 `daily_kline`：读路径已切新库且新表更新；**观察 1–2 周**再归档（crawl 仍可能兜底写入）

**必须先切 API / 双写再归档**

- `yp_topic_*` / `ths_flash` / `xuangubao_pool` / `eastmoney_org_trade` / `sentiment_*` / `emo_mover_interpret`：dashboard 首页/搜索/策略仍打 sources 老表
- `kline_stats` / `hk_kline_stats`：API/health 已切新表；crawl 仍双写，观察后再归档
- `mirror_*`：Tushare quote + 红K 计算 + data_mirror cron，与 `market.*` 并行，需先改 data_mirror 读新库或停 quote 镜像
- `industry_*` / `paper_*` / `cron_*` / `us_*`：业务表，不是 Phase1–3 替换目标

**下一步切表示范候选（改动大于本轮）**

1. sources `yp_topic`：`flow.concept_topic` + JOIN instruments 补股票名
2. `ths_flash` → `text.news_flash`（先让 crawl 双写）
3. crawl 增量改为写新库，再停 crontab 与 cron_tasks 双通道之一

## 6. Dashboard 抽查

| 页面 | API | 库 |
|------|-----|-----|
| 任务页 `page_jobs.js` | `/api/v1/jobs`、quality | **已新库 ops.*** |
| 总览 `page_dashboard.js` | `kline/top`、`sources/ths_flash`、`sources/yp_topic` | 红K 已新表；快讯/题材新优先+回退 |
| 一页纸 `page_onepage.js` | `/onepage`、composite history | 实时/Tushare/文件缓存，不读新 schema |
| 查询 `page_query.js` | tushare quote / composite dossier | data_mirror 老镜像 + 上游 |
| 策略 `page_strategy.js` | `kline/top` | `market.kline_stats`（回退老表） |
