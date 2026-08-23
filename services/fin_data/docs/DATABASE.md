# 数据库说明书（fin_data.db）

> **本文件为旧版平铺表说明书（2026-08-19 前），部分表已退役/更名；现行唯一权威数据字典为 [`DATA_DICTIONARY.md`](./DATA_DICTIONARY.md)（103 张全口径，2026-08-23，含 XTick 表）。本文仅作历史参考。**

## 〇、XTick 补充表（2026-08-23，MySQL 前缀域）

XTick（http://api.xtick.top，白银档）补充源新增 5 张表（DDL：`migrations/20260823_xtick_*.sql`，幂等；查询走 `/api/v1/xtick/*`）。表数口径：88 基线 → **90+**（本轮 +5）。这 5 张表属 MySQL 前缀域新表，**不在**本文件（旧 SQLite 平铺表）结构范围内，字段与来源以 [`DATA_DICTIONARY.md`](./DATA_DICTIONARY.md) 为准：

| 表 | 语义 | 采集任务 |
|---|---|---|
| `market_amount_stat` | 全市场成交统计（单日单行） | `xtick_amount`（交易日 15:40） |
| `fundamental_shareholder_count` | 股东户数 | `xtick_fundamental`（周日 09:00，回看近 7 天） |
| `fundamental_top_holder` | 十大股东 | 同上 |
| `fundamental_top_flow_holder` | 十大流通股东 | 同上 |
| `fundamental_share_capital` | 股本表 | 同上 |

另 1m 分钟K 表 `market_minute_kline` 此前已在（XTick 高频迁移，`xtick_minute1m` 15:40 落库）。

本说明描述 **fin_data.db** 中各张业务表的结构、语义与用途，覆盖：

- 快讯类：`ths_flash`
- 题材类：`yp_topic_daily` / `yp_topic_stocks`
- 池子类：`xuangubao_pool`
- 机构买卖类：`eastmoney_org_trade`
- 情绪异动解读：`emo_mover_interpret`
- 人气股：`sentiment_popular`
- 情绪分析缓存：`sentiment_cache` 🆕
- 行业龙头池：`industry_categories` / `industry_leaders` / `industry_leader_history` 🆕
- 模拟交易：6 张表
- cz100 策略历史回测：`cz_strategy_versions` / `cz_strategy_period_returns` / `cz_strategy_holdings` / `cz_strategy_risk_state` / `cz_strategy_stock_returns` / `cz_strategy_index_changes` / `cz_strategy_index_calendar` 🆕
- 定时任务：`cron_tasks` / `cron_logs`

## 一、数据库位置与初始化

- 默认路径：`data/fin_data.db`
- 可通过：
  - `sync_to_db.py --db /path/to/db`
  - 或各查询函数的 `db_path` 参数指定自定义库。
- 初始化建表：
  - 业务表由 `db.init_db()` 创建
  - 行业龙头池表由 `industry_leaders.init_tables()` 创建（启动时自动调用）
  - 定时任务表由 `cron_store.init_cron_tables()` 创建

---

## 二、业务表结构

### 2.1 `ths_flash`（同花快讯）

- **语义**：同花顺财经快讯原始明细，每行一条快讯。

| 列名 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 主键，同花顺快讯 id |
| seq | INTEGER | 序列号（分页用） |
| title | TEXT | 标题 |
| summary | TEXT | 摘要 |
| create_time | INTEGER | 发布时间（Unix 秒） |
| update_time | INTEGER | 更新时间（Unix 秒） |
| url | TEXT | Web 链接 |
| app_url | TEXT | App 链接 |
| share_url | TEXT | 分享链接 |
| type | INTEGER | 类型 |
| pic_url | TEXT | 配图 URL |
| source | TEXT | 来源 |
| read_amount | INTEGER | 阅读数 |
| share_amount | INTEGER | 分享数 |
| stocks_json | TEXT | 相关股票 JSON 数组 |
| fields_json | TEXT | 相关板块 JSON 数组 |
| tags_json | TEXT | 标签 JSON 数组 |
| date | TEXT | 日期 YYYY-MM-DD（按交易日落地） |
| created_at | TEXT | 入库时间 ISO8601 |

**索引：**

- `idx_ths_flash_date(date)`
- `idx_ths_flash_create_time(create_time)`
- `idx_ths_flash_title(title)`

---

### 2.2 `yp_topic_daily` / `yp_topic_stocks`（优品题材）

#### 2.2.1 `yp_topic_daily`

- **语义**：按日的题材列表，每行代表一个题材在某一天的概况。

| 列名 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 主键 |
| source_id | TEXT | 源 ID，如 `yp_topic` |
| date | TEXT | 题材日期 YYYY-MM-DD（effectiveTime） |
| crawl_date | TEXT | 抓取日期（脚本入参） |
| plate_code | TEXT | 题材代码 sPlateCode |
| plate_name | TEXT | 题材名称 sPlateName |
| parent_name | TEXT | 父级名称 parentName |
| drive_logic | TEXT | 驱动逻辑 driveLogic |
| level | INTEGER | 题材等级 iLevel |
| cons_total | INTEGER | 成分股数量 iConsTotal |
| market | INTEGER | 市场标识 |
| create_time_ts | INTEGER | createTime（秒） |
| update_time_ts | INTEGER | updateTime（秒） |
| raw_json | TEXT | 原始 JSON |
| created_at | TEXT | 入库时间 ISO8601 |

**约束与索引：**

- 唯一键：`(source_id, date, plate_code)`
- `idx_yp_topic_daily_key(source_id, date, plate_code)`（UNIQUE）
- `idx_yp_topic_daily_date(source_id, date)`

#### 2.2.2 `yp_topic_stocks`

- **语义**：题材下的个股列表。

| 列名 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 主键 |
| topic_id | INTEGER | 引用 `yp_topic_daily.id` |
| date | TEXT | 日期 YYYY-MM-DD |
| stock_code | TEXT | 股票代码 |
| stock_name | TEXT | 股票名称 |
| market | INTEGER | 市场标识 |
| reason | TEXT | 上榜理由 |
| rank | INTEGER | 序号/排名 |
| raw_json | TEXT | 原始 JSON |

**索引：**

- `idx_yp_topic_stocks_topic(topic_id)`
- `idx_yp_topic_stocks_date(date)`
- `idx_yp_topic_stocks_code(stock_code, date)`

---

### 2.3 `xuangubao_pool`（选股通全池子）

- **语义**：选股宝盘中涨跌池，按「日期 + 池类型」维度存放个股列表。

| 列名 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 主键 |
| date | TEXT | 日期 YYYY-MM-DD |
| pool_name | TEXT | 池类型：limit_up / limit_down / ... |
| symbol | TEXT | 股票代码，如 001260.SZ |
| stock_chi_name | TEXT | 股票中文名 |
| price | REAL | 当前价 |
| change_percent | REAL | 涨跌幅（0.1 表示 10%） |
| limit_up_days | INTEGER | 连板天数 |
| break_limit_up_times | INTEGER | 炸板次数 |
| first_limit_up | INTEGER | 首次涨停时间戳（秒） |
| last_limit_up | INTEGER | 最近涨停时间戳（秒） |
| surge_reason | TEXT | 提取后的上榜理由 |
| rank | INTEGER | 序号（池内从 0/1 起） |
| raw_json | TEXT | 原始 JSON |
| created_at | TEXT | 入库时间 ISO8601 |

**索引：**

- `idx_xuangubao_pool_date_pool(date, pool_name)`
- `idx_xuangubao_pool_date_symbol(date, symbol)`
- `idx_xuangubao_pool_symbol_date(symbol, date)`

---

### 2.4 `eastmoney_org_trade`（机构买卖 · 东方财富）

- **语义**：机构买卖明细，每行 = 某交易日的一只股票机构买卖汇总。

| 列名 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 主键 |
| date | TEXT | 交易日期 YYYY-MM-DD |
| secucode | TEXT | 带市场代码，如 002281.SZ |
| security_code | TEXT | 6 位代码 |
| security_name_abbr | TEXT | 股票简称 |
| close_price | REAL | 收盘价 |
| change_rate | REAL | 涨跌幅（%） |
| buy_amt | REAL | 买入金额（元） |
| sell_amt | REAL | 卖出金额（元） |
| net_buy_amt | REAL | 净买入额（元） |
| explanation | TEXT | 上榜原因 |
| market | TEXT | 市场，如 深市/沪市 |
| buy_count | INTEGER | 买入机构家数 |
| sell_count | INTEGER | 卖出机构家数 |
| rank | INTEGER | 当日按净买入排序（从 0 起） |
| raw_json | TEXT | 原始接口单条 JSON |
| created_at | TEXT | 入库时间 ISO8601 |

**索引：**

- `idx_eastmoney_org_trade_date(date)`
- `idx_eastmoney_org_trade_date_secucode(date, secucode)`
- `idx_eastmoney_org_trade_secucode_date(secucode, date)`

---

### 2.5 `emo_mover_interpret`（情绪异动解读）

- **语义**：盘中“情绪为王 → 异动解读”维度的数据抽象。  
  当前实现基于选股宝 `limit_up` 涨停池的 `surge_reason` 字段，沉淀为“个股异动解读”，方便盘中/盘后从情绪视角复盘。

| 列名 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 主键 |
| ts | INTEGER | 异动/解读时间戳（秒，Beijing 时区） |
| date | TEXT | 日期 YYYY-MM-DD（由 ts 或传入 date 推导） |
| symbol | TEXT | 股票代码，如 000537.SZ |
| name | TEXT | 股票简称 |
| mover_type | TEXT | 异动类型（如“涨停异动”等） |
| title | TEXT | 标题（暂未使用，保留扩展位） |
| content | TEXT | 异动解读正文（由 `surge_reason.stock_reason` + 相关板块理由 + 连板信息拼接） |
| tags_json | TEXT | 标签 JSON 数组（主要是板块名，如“智能电网”“风电”等） |
| source | TEXT | 数据来源标识，如 `xuangubao_limit_up` |
| raw_json | TEXT | 原始 JSON（存放整条池子数据） |
| created_at | TEXT | 入库时间 ISO8601 |

**索引：**

- `idx_emo_mover_date(date)`
- `idx_emo_mover_symbol_date(symbol, date)`
- `idx_emo_mover_ts(ts)`

---

## 三、定时任务相关表

### 3.1 `cron_tasks`

- **语义**：定时任务配置，绑定到某个 `source_id`。

| 列名 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 主键 |
| source_id | TEXT | 源 ID，如 ths_flash / yp_topic / xuangubao_pool / eastmoney_org_trade |
| label | TEXT | 任务说明，可为空 |
| cron_expr | TEXT | Cron 表达式（分 时 日 月 周） |
| enabled | INTEGER | 是否启用（1/0） |
| created_at | TEXT | 创建时间 |
| updated_at | TEXT | 最近更新时间 |

### 3.2 `cron_logs`

- **语义**：定时任务执行日志。

| 列名 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 主键 |
| task_id | INTEGER | 引用 `cron_tasks.id` |
| started_at | TEXT | 开始时间 |
| finished_at | TEXT | 结束时间 |
| status | TEXT | 状态：running / success / failed |
| output | TEXT | 进程输出（stdout+stderr） |
| error_msg | TEXT | 错误信息或 exit code |

**索引：**

- `idx_cron_logs_task_id(task_id)`
- `idx_cron_logs_started_at(started_at)`

---

### 2.7 `sentiment_cache`（情绪分析缓存）🆕

- **语义**：五因子情绪分析的定时缓存结果，每次分析生成一条记录。交易时段每 15 分钟更新一次。

| 列名 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 主键 |
| date | TEXT | 日期 YYYY-MM-DD |
| time | TEXT | 时间 HH:MM |
| composite_score | REAL | 综合情绪得分（0~1） |
| level | TEXT | 情绪等级（极度恐慌/恐慌/偏空/中性/偏多/乐观/极度乐观） |
| action | TEXT | 操作建议（重仓买入/分批买入/.../减仓止盈） |
| direction | TEXT | 操作方向（强烈做多/做多/.../谨慎） |
| factors_json | TEXT | 五因子评分明细 JSON |
| advice_json | TEXT | 操作建议详情 JSON |
| distribution_json | TEXT | 情感分布 JSON（正面/中性/负面占比） |
| keywords_json | TEXT | 关键词 TOP10 JSON |
| market_summary_json | TEXT | 市场行情快照 JSON |
| dynamic_tips_json | TEXT | 动态市场要点 JSON |
| report_filename | TEXT | HTML 报告文件名 |
| is_mock | INTEGER | 历史字段，固定写 0（已移除 mock 降级） |
| post_count | INTEGER | 分析的社区帖子数量 |
| flash_count | INTEGER | 分析的快讯数量 |
| elapsed_seconds | REAL | 分析耗时（秒） |
| created_at | TEXT | 入库时间 ISO8601 |

**约束与索引：**

- 唯一键：`(date, time)`
- `idx_sentiment_cache_date(date)`

**JSON 字段结构示例**：

`factors_json`:
```json
{
  "text_sentiment": {"score": 0.85, "weight": 0.25, "detail": {...}},
  "fund_flow": {"score": 0.62, "weight": 0.20, "detail": {...}},
  "market_breadth": {"score": 0.74, "weight": 0.25, "detail": {...}},
  "technical": {"score": 0.65, "weight": 0.15, "detail": {...}},
  "emotion_strength": {"score": 0.57, "weight": 0.15, "detail": {...}}
}
```

`advice_json`:
```json
{
  "action": "持股待涨",
  "direction": "持有",
  "signal_icon": "🟡",
  "risk": "中",
  "confidence": "中等",
  "reasoning": "市场情绪偏乐观...",
  "tips": ["顺势持有", "分批设置止盈"]
}
```

---

### 2.9 `industry_categories` / `industry_leaders` / `industry_leader_history`（行业龙头池 🆕）

由 `industry_leaders/schema.py` 管理，使用 `industry_` 前缀避免与主库冲突。

#### `industry_categories`（行业分类）

| 列名 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 自增主键 |
| code | TEXT | 行业代码，唯一（如 `IND_SEMI`） |
| name | TEXT | 行业名称 |
| parent_code | TEXT | 父级行业代码（NULL=根节点） |
| level | INTEGER | 层级（1=一级, 2=二级, 3=三级） |
| source | TEXT | 来源（`manual` / `sw` / `em` / `yp_topic`） |
| description | TEXT | 描述 |
| created_at | TEXT | 创建时间 |
| updated_at | TEXT | 更新时间 |

索引：`parent_code`、`level`

#### `industry_leaders`（龙头池核心表）

| 列名 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 自增主键 |
| industry_code | TEXT | 关联 `industry_categories.code` |
| stock_code | TEXT | A 股 6 位 / 港股 5 位（前导零） |
| stock_name | TEXT | 股票名称 |
| listing | TEXT | `CN`=A 股 / `HK`=港股（默认 CN） |
| tier | INTEGER | 1=绝对龙头 2=次龙头 3=候选 |
| tag | TEXT | `absolute` / `sub` / `candidate` / `fallen_angel` |
| source | TEXT | 来源（`manual` / `yp_topic` / `eastmoney_org_trade` / `kline_stats` / `xuangubao_pool` / `auto_consensus`） |
| reason | TEXT | 入选理由 |
| score | REAL | 综合评分（累加制，衰减 2/日） |
| start_date | TEXT | 入池日 `YYYY-MM-DD` |
| end_date | TEXT | 退池日（`NULL`=在池） |
| extra_json | TEXT | 扩展字段 JSON |
| created_at | TEXT | 创建时间 |
| updated_at | TEXT | 更新时间 |

唯一约束：`UNIQUE(industry_code, stock_code, listing, start_date)`
索引：`(industry_code, end_date)`、`stock_code`、`tier`

#### `industry_leader_history`（变更轨迹）

| 列名 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 自增主键 |
| leader_id | INTEGER | 关联 `industry_leaders.id` |
| industry_code | TEXT | 行业代码 |
| stock_code | TEXT | 股票代码 |
| change_type | TEXT | `added` / `promoted` / `demoted` / `removed` / `score_updated` / `decayed` / `auto_admit_pending_*` |
| from_value | TEXT | 变更前快照 JSON |
| to_value | TEXT | 变更后快照 JSON |
| note | TEXT | 备注 |
| created_at | TEXT | 事件时间 |

索引：`leader_id`、`stock_code`

---

## 四、数据同步与落库方式概览

| 数据源 | JSON 落盘目录 | 写库脚本 / 入口 | 目标表 |
|--------|----------------|-----------------|--------|
| 同花快讯 | `data/ths_flash/` | `sync_to_db.py` / `crawl_ths_flash.py` | `ths_flash` |
| 优品题材 | 无统一 JSON（直接入库） | `crawl_yp_topic.py` | `yp_topic_daily` / `yp_topic_stocks` |
| 选股通全 | `data/xuangubao_pool/` | `crawl_xuangubao_pool.py` | `xuangubao_pool` |
| 机构买卖（东财） | `data/eastmoney_org_trade/` | `crawl_eastmoney_org_trade.py` | `eastmoney_org_trade` |
| 情绪异动解读 | `data/emo_mover_interpret/` | `crawl_emo_mover_interpret.py` | `emo_mover_interpret` |
| 人气股 | 无 | `crawl_sentiment_popular.py` | `sentiment_popular` |
| 情绪分析 🆕 | 无（结果存 DB） | `crawl_sentiment.py` | `sentiment_cache` |
| 行业龙头池 🆕 | 种子 pack（代码内） | `industry_leaders.cli seed-pack` / `importer.import_all` | `industry_categories` / `industry_leaders` / `industry_leader_history` |

---

## 五、cz100 策略历史回测（cz_strategy_*）

> 由 `cz100/v5/migrate/migrate_to_fin_data.py` 一次性导入；保存 V1（基线）/ V4（consensus overlay）/ V5（trend filter，当前生产）三版完整历史回测产物。`is_live=1` 标识当前实盘版本（v5）。

**索引基准日**：股票池基于 中证 cz100 成长指数（980080）；回测区间 2007-02-12 → 2026-02-09，77 期季频。

### 5.1 `cz_strategy_versions`（策略元信息，3 行）

| 列 | 类型 | 说明 |
|---|---|---|
| version | VARCHAR(16) PK | `v1` / `v4` / `v5` |
| description | VARCHAR(512) | 因子结构简述 |
| first_rb / last_rb | VARCHAR(8) | 首尾再平衡日 |
| n_periods | INT | 期数（77） |
| years | DOUBLE | 年化窗口长度 |
| final_nav | DOUBLE | 末值净值 |
| cagr | DOUBLE | 年化复合 |
| max_drawdown | DOUBLE | 最大回撤（负数） |
| final_nav_csi300 / cagr_csi300 / mdd_csi300 | DOUBLE | CSI300 基准指标 |
| final_nav_chinext / cagr_chinext / mdd_chinext | DOUBLE | 创业板指基准指标 |
| alpha_vs_csi300 / alpha_vs_chinext | DOUBLE | CAGR 差（pp） |
| sharpe / sortino / calmar | DOUBLE | 风险调整收益（季频年化 √4） |
| win_rate | DOUBLE | 全 77 期里 ret>0 占比（risk_off 期 ret=0 不算赢） |
| is_live | INT | 当前生产版本标识，目前仅 v5=1 |
| locked_at | DATETIME | 入库时间 |

### 5.2 `cz_strategy_period_returns`（季度调仓收益，231 行 = 3×77）

| 列 | 类型 | 说明 |
|---|---|---|
| version | VARCHAR(16) | v1 / v4 / v5 |
| rb_date | VARCHAR(8) | 再平衡日 YYYYMMDD |
| next_rb | VARCHAR(8) | 下一调仓日 |
| n_held | INT | 当期持仓数 |
| ret_strategy / ret_csi300 / ret_chinext | DOUBLE | 期间收益 |
| nav_strategy / nav_csi300 / nav_chinext | DOUBLE | 累计净值（NAV） |

PK：`(version, rb_date)`；索引 `(rb_date)`。

### 5.3 `cz_strategy_holdings`（持仓明细，9161 行）

| 列 | 类型 | 说明 |
|---|---|---|
| version | VARCHAR(16) | v4（5569 行）/ v5（3592 行） |
| rb_date | VARCHAR(8) | 再平衡日 |
| ts_code | VARCHAR(16) | 股票代码 600867.SH |
| name | VARCHAR(64) | 股票名 |
| composite_rank | INT | 1..n 池内排名（按 pct_blend 排序） |
| g1 | DOUBLE | SUE/QoQ 强度 |
| g2 | DOUBLE | consensus 一致性 |
| g3 / g4 | DOUBLE | 辅助因子 |
| total_mv | DOUBLE | 总市值（万元） |

PK：`(version, rb_date, ts_code)`；索引 `(rb_date)`、`(ts_code)`。

> **V5 持仓 ≠ V4 持仓 × 1**：V5 在 28 个 risk_off 期实际持现金，所以 V5 holdings 仅在 49 个 risk_on 期写入（= V4 该期持仓的副本）。要查 "V5 实盘任意日的持仓"，需 join risk_state 判 state。

### 5.4 `cz_strategy_risk_state`（V5 风险开关 + 诊断，77 行）

| 列 | 类型 | 说明 |
|---|---|---|
| rb_date | VARCHAR(8) PK | 再平衡日 |
| next_rb | VARCHAR(8) | 下一调仓日 |
| state | VARCHAR(16) | `risk_on` / `risk_off` |
| csi_close | DOUBLE | CSI300 当日收盘 |
| sma200 | DOUBLE | CSI300 200 日移动均线 |
| mom60d | DOUBLE | CSI300 60 日动量（close[t]/close[t-60]-1） |
| ret_v4 / ret_v5 | DOUBLE | 同期 V4 / V5 期间收益 |
| diff | DOUBLE | ret_v5 - ret_v4 |
| nav_v4 / nav_v5 | DOUBLE | 同期累计净值 |

**信号**：`state='risk_off' ⟺ csi_close < sma200 AND mom60d < 0`；当期 V5 全清仓持现金（ret_v5=0）。

### 5.5 `cz_strategy_stock_returns`（单股期间收益，14727 行）

| 列 | 类型 | 说明 |
|---|---|---|
| version | VARCHAR(16) | v1 / v4 / v5 |
| rb_date | VARCHAR(8) | 再平衡日 |
| ts_code | VARCHAR(16) | 股票代码 |
| ret | DOUBLE | 该股票当期持有收益 |

PK：`(version, rb_date, ts_code)`；索引 `(rb_date)`、`(ts_code)`。

V1=5568 + V4=5568 + V5=3591；V5 同样仅 risk_on 期写入（持现金期没有"股票收益"概念）。

### 5.6 `cz_strategy_index_changes`（980080 指数官方成分股进出日志，5068 行）

| 列 | 类型 | 说明 |
|---|---|---|
| change_date | VARCHAR(8) | 调整日 YYYYMMDD |
| ts_code | VARCHAR(16) | 股票代码 |
| name | VARCHAR(64) | 股票名（含 `(退)` 标识等） |
| event | VARCHAR(16) | `in` / `out` |
| reason | VARCHAR(16) | `initial`(5) / `rule_in`(2579) / `rule_out`(2484) |

PK：`(change_date, ts_code)`；索引 `(change_date)`、`(ts_code)`。

> 这是**指数本体**的成分股变更日志，与 `cz_strategy_holdings`（V4/V5 策略持仓）**口径不同**。要重建任意日的成分股集合，按 change_date 时序累计 `in - out` 即可（参考 fin-data-cz-strategy skill 的 Q9/Q10）。

### 5.7 `cz_strategy_index_calendar`（80 期调整日历，含 tier）

| 列 | 类型 | 说明 |
|---|---|---|
| rb_date | VARCHAR(8) PK | 80 个再平衡日（2007-02 至 2026-11） |
| tier | VARCHAR(16) | 数据可信度分档 |

`tier` 三档：
- `live`（9 期）：实时指数发布期，2024 年后官方权威
- `restated`（51 期）：官方追溯快照，2014–2024
- `simulated`（20 期）：早期反推，2007–2014（指数 980080 官方发布前），**早期成分股不一定准确**

引用早期数据时建议同时查 tier 字段标注可信度。

### 5.8 来源与重导

源数据全部在 `/root/.claude/bgjobs/scripts/cz100/{cz100-backtest, state.db, v4, v5}/`（`state.db.inout_changes` / `state.db.rebalance_dates` 是 5.6/5.7 的源）。重新导入：

```bash
/root/workspace/ai-agent-platform/services/fin_data/.venv/bin/python \
    /root/.claude/bgjobs/scripts/cz100/v5/migrate/migrate_to_fin_data.py --dry-run
# 确认无误后：
/root/workspace/ai-agent-platform/services/fin_data/.venv/bin/python \
    /root/.claude/bgjobs/scripts/cz100/v5/migrate/migrate_to_fin_data.py --apply
```

INSERT OR REPLACE 幂等。如需重置 schema，先手工 `DROP TABLE cz_strategy_*` 再 apply。

---

## 六、测试

数据库相关单测位于 `tests/test_db.py`，覆盖：

- `ths_flash` 写入 / 查询 / 盘前 / 搜索 / 最新 / 计数 / 日期列表
- `xuangubao_pool` 表存在性、按日写入与按池/按日查询
- `eastmoney_org_trade` 表存在性、按日写入 / 按日查询 / 搜索 / 计数
- `emo_mover_interpret` 表存在性、按日写入 / 按日查询 / 范围查询 / 搜索 / 计数

运行方式：

```bash
pip install pytest
python3 -m pytest tests/ -v
```

