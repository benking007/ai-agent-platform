# 数据库说明书（fin_data.db）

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
| is_mock | INTEGER | 是否使用模拟数据（0/1） |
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

## 五、测试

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

