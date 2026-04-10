# 数据库 API 说明书（Python & HTTP）

本说明聚焦于围绕 `fin_data.db` 的两类访问方式：

- **Python 层**：`db.py` / `cron_store.py` 中的函数接口
- **HTTP 层**：`/api/v1/sources/...` 与 `/api/v1/cron/...` 统一 API

表结构详见 `docs/DATABASE.md`。

---

## 一、Python API（db.py）

所有函数均支持可选参数 `db_path: Optional[str]`，默认指向 `data/fin_data.db`。

### 1.1 通用

- **`get_db_path() -> str`**
  - 返回默认数据库路径 `data/fin_data.db`。

- **`get_connection(db_path: Optional[str]) -> sqlite3.Connection`**
  - 自动创建父目录；
  - 设置 `row_factory = sqlite3.Row`；
  - 启用 `PRAGMA foreign_keys = ON`。

- **`init_db(db_path: Optional[str]) -> None`**
  - 根据 `SCHEMA_SQL` 创建业务表及索引：
  - 包含：`ths_flash`、`yp_topic_daily`、`yp_topic_stocks`、`xuangubao_pool`、`eastmoney_org_trade`、`emo_mover_interpret`。

---

### 1.2 同花快讯（ths_flash）

写入：

- **`upsert_items(items: list[dict], date_str: str, db_path=None) -> int`**

查询：

- `list_by_date(date_str, db_path=None) -> list[dict]`
- `list_by_date_range(start_date, end_date, db_path=None) -> list[dict]`
- `list_premarket(date_str, db_path=None) -> list[dict]`
- `search(keyword, limit=100, db_path=None) -> list[dict]`
- `get_latest(limit=20, db_path=None) -> list[dict]`
- `get_by_id(flash_id, db_path=None) -> Optional[dict]`
- `count_by_date(date_str, db_path=None) -> int`
- `list_dates(db_path=None) -> list[str]`

---

### 1.3 优品题材（yp_topic_daily / yp_topic_stocks）

写入：

- `upsert_yp_topic_daily(items, date_str, source_id="yp_topic", db_path=None) -> list[int]`
- `replace_yp_topic_stocks(topic_id, date_str, stocks, db_path=None) -> int`

查询：

- `list_yp_topic_dates(source_id="yp_topic", db_path=None) -> list[str]`
- `list_yp_topic_by_date(date_str, source_id="yp_topic", max_stocks_per_topic=5, db_path=None) -> list[dict]`
- `search_yp_topic(keyword, source_id="yp_topic", limit_topics=50, max_stocks_per_topic=5, db_path=None) -> list[dict]`
- `get_yp_topic_detail(topic_id, db_path=None) -> Optional[dict]`

---

### 1.4 选股通全（xuangubao_pool）

写入：

- `upsert_xuangubao_pool_day(date_str, pools: dict[str, list[dict]], db_path=None) -> int`

查询：

- `list_xuangubao_pool_dates(db_path=None) -> list[str]`
- `list_xuangubao_pool_by_date(date_str, pool_name=None, db_path=None) -> Any`
- `search_xuangubao_pool(keyword, limit=100, db_path=None) -> list[dict]`
- `count_xuangubao_pool_by_date(date_str, db_path=None) -> int`

---

### 1.5 机构买卖（eastmoney_org_trade）

写入：

- `upsert_eastmoney_org_trade_day(date_str, items: list[dict], db_path=None) -> int`

查询：

- `list_eastmoney_org_trade_dates(db_path=None) -> list[str]`
- `list_eastmoney_org_trade_by_date(date_str, db_path=None) -> list[dict]`
- `search_eastmoney_org_trade(keyword, limit=100, db_path=None) -> list[dict]`
- `count_eastmoney_org_trade_by_date(date_str, db_path=None) -> int`

---

### 1.6 情绪异动解读（emo_mover_interpret）

写入：

- **`upsert_emo_mover(items: list[dict], db_path=None) -> int`**
  - 将一批异动解读写入 `emo_mover_interpret`。
  - 每个 `item` 建议统一字段：
    - `ts, date, symbol, name, mover_type, title, content, tags, source, raw`。

查询：

- **`list_emo_mover_dates(db_path=None) -> list[str]`**
  - 已有异动解读数据的日期列表。

- **`list_emo_mover_by_date(date_str, symbol=None, db_path=None) -> list[dict]`**
  - 按日期查询全部异动解读，可选按股票代码过滤，按 `ts ASC` 排序。

- **`list_emo_mover_by_range(start_date, end_date, symbol=None, db_path=None) -> list[dict]`**
  - 按日期范围查询。

- **`search_emo_mover(keyword, limit=100, db_path=None) -> list[dict]`**
  - 在 `title / content / name` 中搜索，按 `ts DESC` 排序。

- **`count_emo_mover_by_date(date_str, db_path=None) -> int`**
  - 某日异动解读条数。

---

### 1.7 人气股（sentiment_popular）

写入：

- **`upsert_sentiment_popular_day(date_str: str, items: list[dict], db_path=None) -> int`**
  - 将某日的同花顺人气股 TopN 列表写入 `sentiment_popular` 表；
  - 表按 `(date, symbol_code)` 建唯一键，函数内部使用 `INSERT OR REPLACE` 做「同日同股覆盖写入」，避免重复。

查询：

- **`list_sentiment_popular_dates(db_path=None) -> list[str]`**
  - 返回已有「人气股」数据的日期列表（降序）。

- **`list_sentiment_popular_by_date(date_str, db_path=None) -> list[dict]`**
  - 返回指定日期的全部人气股记录，按 `rank ASC, symbol_code ASC` 排序。

- **`search_sentiment_popular(keyword, limit=100, db_path=None) -> list[dict]`**
  - 在 `symbol_code / symbol_name` 上做模糊搜索，按 `date DESC, rank ASC` 返回最近的若干记录。

- **`count_sentiment_popular_by_date(date_str, db_path=None) -> int`**
  - 某日人气股记录条数。

---

### 1.8 情绪分析缓存（sentiment_cache）🆕

写入：

- **`upsert_sentiment_cache(data: dict, db_path=None) -> None`**
  - 将一条五因子分析结果写入 `sentiment_cache` 表。
  - `data` 字典应包含：`composite_score`、`level`、`advice`（dict）、`factors`（dict）、`distribution`（dict）、`keywords`（list）、`market_summary`（dict）、`dynamic_tips`（list）、`report_filename`、`is_mock`、`post_count`、`flash_count`、`elapsed_seconds`。
  - 按 `(date, time)` 做 `INSERT OR REPLACE`，同一时段最多一条。

查询：

- **`get_sentiment_cache_latest(limit=1, db_path=None) -> list[dict]`**
  - 获取最新的情绪分析缓存记录。JSON 字段自动解析为 Python 对象。
  - 返回格式中，`factors_json` → `factors`、`advice_json` → `advice`，已自动展开。

- **`list_sentiment_cache_dates(db_path=None) -> list[str]`**
  - 返回有情绪分析缓存的日期列表（降序）。

- **`list_sentiment_cache_by_date(date_str, db_path=None) -> list[dict]`**
  - 获取某日所有情绪分析缓存记录（按时间降序），可查看一天内多次分析的结果变化。

- **`search_sentiment_cache(keyword, limit=50, db_path=None) -> list[dict]`**
  - 在 `level`、`action`、`direction` 上做模糊搜索。

- **`count_sentiment_cache_by_date(date_str, db_path=None) -> int`**
  - 某日情绪分析缓存条数。

---

## 二、定时任务 Python API（cron_store.py / scheduler.py）

同原有文档：包含 `init_cron_tables`、`create_task`、`update_task`、`delete_task`、`list_tasks`、`add_log`、`update_log`、`list_logs`、`get_log`、`run_task_impl`、`run_task_now` 以及调度器的 `reload_jobs/start_scheduler/shutdown_scheduler` 等；行为未变，此处不赘述。

**新增的爬虫命令**：`sentiment_analysis` → `python3 crawl_sentiment.py`

---

## 三、HTTP API（/api/v1/sources）

所有接口由 `api_routes.py` 暴露，基于 `sources.py` 中的 `SOURCES` 注册表与 handlers。

### 3.1 列出数据源

- `GET /api/v1/sources`

返回示例（省略描述字段）：

```json
{
  "sources": [
    {"id": "ths_flash", "name": "同花快讯"},
    {"id": "yp_topic", "name": "优品题材"},
    {"id": "xuangubao_pool", "name": "选股通全"},
    {"id": "eastmoney_org_trade", "name": "机构买卖（东财）"},
    {"id": "emo_mover_interpret", "name": "情绪异动解读"},
    {"id": "sentiment_popular", "name": "人气股（同花顺）"},
    {"id": "sentiment_analysis", "name": "市场情绪分析"}
  ]
}
```

---

### 3.2 日期列表

- `GET /api/v1/sources/{source_id}/dates`

用于列出各源已有数据的日期列表，例如：

```json
{
  "source_id": "emo_mover_interpret",
  "dates": ["2026-03-10"],
  "count": 1
}
```

---

### 3.3 关键词搜索

- `GET /api/v1/sources/{source_id}/search?q=关键词&limit=100`

语义按源区别：

- `ths_flash`：标题 / 摘要搜索快讯；
- `yp_topic`：题材名 / 驱动逻辑 / 个股名搜索题材卡片；
- `xuangubao_pool`：股票名 / 代码 / 上榜理由搜索池子记录；
- `eastmoney_org_trade`：股票代码 / 简称 / 上榜原因搜索机构买卖记录；
- `emo_mover_interpret`：股票名 / 代码 / 异动关键词搜索情绪异动解读；
- `sentiment_popular`：股票名 / 代码搜索「人气股 TopN」记录。

响应结构：

```json
{
  "source_id": "emo_mover_interpret",
  "keyword": "绿发电力",
  "count": 1,
  "items": [
    {
      "ts": 1773105900,
      "date": "2026-03-10",
      "symbol": "000537.SZ",
      "name": "绿发电力",
      "mover_type": "涨停异动",
      "content": "……",
      "tags": ["智能电网"],
      "source": "xuangubao_limit_up"
    }
  ]
}
```

---

### 3.4 按日 / 日期范围查询

- `GET /api/v1/sources/{source_id}/list`

通用参数：

- `date=YYYY-MM-DD`：单日；
- `start=YYYY-MM-DD&end=YYYY-MM-DD`：日期范围（部分源仅支持 `start=end`）；
- `pool_name`：仅 `xuangubao_pool` 使用。

各源行为补充 `emo_mover_interpret` / `sentiment_popular` 后如下：

- `ths_flash`：按日 / 范围返回快讯列表；
- `yp_topic`：仅支持单日；
- `xuangubao_pool`：按日 + 池类型或全池返回；
- `eastmoney_org_trade`：仅支持单日（`date` 或 `start=end`）；
- **`emo_mover_interpret`**：
  - `?date=YYYY-MM-DD`：返回该日全部异动解读，按 `ts ASC` 排序；
  - `?start=YYYY-MM-DD&end=YYYY-MM-DD`：按日期范围聚合返回；
- **`sentiment_popular`**：
  - 目前仅支持单日查询：`?date=YYYY-MM-DD`；
  - 返回该日的人气股列表（通常为 TopN），按 `rank ASC` 排序。

---

### 3.5 盘前 / 最新 / 按 ID

- `premarket` 与 `latest` / `item` 行为保持原有约定；  
  `emo_mover_interpret` 不支持 `premarket` 与 `latest` / `item`，调用时将返回空或 404（由 handlers 决定）。

---

## 四、HTTP API（/api/v1/cron）

定时任务相关接口不变：`GET/POST /api/v1/cron/tasks`、`PATCH/DELETE /api/v1/cron/tasks/{id}`、`POST /api/v1/cron/tasks/{id}/run`、`GET /api/v1/cron/tasks/{id}/logs`、`GET /api/v1/cron/logs/{log_id}`。  
唯一需要注意的是，现在可以创建 `source_id = "emo_mover_interpret"` 的任务，定时执行 `crawl_emo_mover_interpret.py` 抓取「情绪异动解读」。  

---

## 四-B、情绪分析 API（/api/v1/sentiment）🆕

情绪分析接口读取定时任务预生成的缓存结果（存储在 `sentiment_cache` 表中），响应 <10ms。

### 完整分析

- `GET /api/v1/sentiment/analysis`

返回综合评分、操作建议、五因子明细、情感分布、关键词等全部分析结果。

响应示例：

```json
{
  "_meta": {
    "cached": true,
    "generated_at": "2026-04-10T14:30:00",
    "is_mock": false
  },
  "composite_score": 0.6889,
  "level": "偏多",
  "advice": {
    "action": "持股待涨",
    "direction": "持有",
    "signal_icon": "🟡",
    "risk": "中",
    "confidence": "中等",
    "reasoning": "市场情绪偏乐观，趋势向好..."
  },
  "factors": {
    "text_sentiment": {"score": 0.79, "weight": 0.25, "detail": {...}},
    "fund_flow": {"score": 0.62, "weight": 0.20, "detail": {...}},
    "market_breadth": {"score": 0.74, "weight": 0.25, "detail": {...}},
    "technical": {"score": 0.65, "weight": 0.15, "detail": {...}},
    "emotion_strength": {"score": 0.57, "weight": 0.15, "detail": {...}}
  },
  "dynamic_tips": ["涨停 48 只 / 跌停 2 只，赚钱效应强", ...],
  "distribution": {"positive": 89.5, "neutral": 0.0, "negative": 10.5},
  "keywords": [{"word": "基金", "count": 15}, ...]
}
```

### 操作建议（轻量）

- `GET /api/v1/sentiment/advice`

仅返回操作建议和综合评分，适合 Agent 快速获取结论。

### 五因子明细

- `GET /api/v1/sentiment/factors`

返回五个因子的详细评分和计算过程。

### 市场行情快照

- `GET /api/v1/sentiment/market`

返回最近一次分析时的指数行情、涨跌停、北向资金数据。

### 报告

- `GET /api/v1/sentiment/report/latest` — 获取最新报告信息
- `GET /api/v1/sentiment/report/download/{filename}` — 下载 HTML 报告

### 手动刷新

- `POST /api/v1/sentiment/refresh?cookie=xxx`

实时执行一次五因子分析（约 15-30 秒），结果写入数据库。仅供管理员手动使用。

---

## 五、实时行情 API（/api/v1/realtime/quotes）

除了基于本地 SQLite 的历史/结构化查询外，服务还提供一个**不落库**的实时行情 API，用于直接从腾讯行情接口获取指数与个股的最新报价。

- 路径：`GET /api/v1/realtime/quotes`
- 数据来源：`https://qt.gtimg.cn`
- 特点：
  - 每次请求实时拉取，不依赖 `fin_data.db`；
  - 支持指数代码（如 `sh000001`）与个股代码（如 `sh600570`）混合；
  - 默认返回一组常用大盘指数。

### 5.1 请求参数

- `symbols`（可选，字符串）：
  - 逗号分隔的 `sh`/`sz` 代码列表，例如：
    - `symbols=sh000001,sz399001,sh600570`
  - 为空时使用内置默认列表：
    - `sh000001,sz399001,sz399006,sh000016,sh000300,sh000905,sh000985`

### 5.2 响应结构

```json
{
  "source": "qt.gtimg.cn",
  "fetched_at": "2026-03-12T15:20:30+08:00",
  "count": 3,
  "items": [
    {
      "symbol": "sh000001",
      "code": "000001",
      "name": "上证指数",
      "last": 3050.12,
      "prev_close": 3048.33,
      "open": 3052.00,
      "high": 3060.00,
      "low": 3040.00,
      "change": 1.79,
      "change_percent": 0.06,
      "volume": 123456789,
      "time": "2026-03-12T15:20:00+08:00",
      "raw_type": "index"
    },
    {
      "symbol": "sh600570",
      "code": "600570",
      "name": "某股票",
      "last": 25.36,
      "prev_close": 24.80,
      "open": 24.90,
      "high": 25.80,
      "low": 24.80,
      "change": 0.56,
      "change_percent": 2.26,
      "volume": 3456789,
      "time": "2026-03-12T15:20:00+08:00",
      "raw_type": "stock"
    }
  ]
}
```

字段说明：

- `symbol`：带市场前缀的完整代码（如 `sh000001`、`sz399001`、`sh600570`）。
- `code`：纯代码（如 `000001`、`399001`、`600570`）。
- `name`：中文名称（指数名 / 股票简称）。
- `last`：最新价。
- `prev_close`：昨收价。
- `open`：今开价。
- `high` / `low`：当日最高 / 最低价。
- `change`：涨跌额。
- `change_percent`：涨跌幅（百分比数值，例如 `0.06` 表示 `0.06%`）。
- `volume`：成交量（单位：手）。
- `time`：报价时间（从腾讯字段解析，ISO8601，北京时间）。
- `raw_type`：简单区分 `"index"`（常用指数）与 `"stock"`（个股），主要用于前端展示。

---

## 六、实时条件选股 API（/api/v1/realtime/conditions）

除了报价类实时接口外，服务还提供一个**实时条件选股 API**，用于通过海通选股平台的条件接口获取一组符合特定形态/主题的股票列表。该接口同样**不落库**。

- 路径：`GET /api/v1/realtime/conditions`
- 上游数据源：`https://mall.95579.com/pcmall/condition/1400006.do`
- 特点：
  - 支持预设策略 ID（推荐使用）与自由文本条件两种调用方式；
  - 当前仅对上游返回做**整体透传**，不拆解字段。

### 6.1 请求参数

- `strategy`（可选，字符串）：
  - 预设策略 ID，优先于 `q` 使用。当前支持约 **29 类**条件（含新高新低、估值、业绩、均线、涨跌幅连续、BOLL、MACD、形态、主题等），部分支持参数（如 n 日内、n 天、市盈率区间、周期等）。
  - **完整策略列表、参数说明与默认值**见项目文档：**`docs/realtime-conditions-review.md`**（从项目根 .openclaw 起）。此处仅列部分示例：
    - `new_high` → `创历史新高`；`new_low` → 创历史新低（可 n 日内，默认 5）
    - `pe_positive` / `pe_range` → 市盈率；`profit_growth` → 净利润增长率（可 n 年 x%）
    - `ma_bull_align` / `ma_converge` / `ma_5_cross_10` / `price_above_250ma` → 均线类
    - `change_consecutive_*` → 涨跌幅连续 n 天四档；`boll_timed` / `macd_timed` → 带周期
    - `box_breakout` / `laoya_head` / `w_bottom` / `chushui_furong` / `duofang_pao` → 形态
    - `pv` / `brain_machine` / `storage` / `ai_agent` → 主题；`earnings_jump` / `low_pb_pe` / `inst_research` / `ah_premium` → 其他

- `q`（可选，字符串）：
  - 自由文本条件，当 `strategy` 未提供或未匹配成功时使用；
  - 与 `strategy` 至少需提供一个，否则返回 400。

- `limit`（可选，整数，默认 200，范围 1–500）：
  - 对应上游接口的 `limit`。

- `add_index`（可选，整数，默认 1，仅允许 0 或 1）：
  - 对应上游接口的 `add_index`，通常使用 1。

### 6.2 响应结构

当前版本不解析上游字段，对上游 JSON 结果做整体透传，包装为：

```json
{
  "source": "mall.95579.com",
  "strategy": "box_breakout",
  "query": "箱体突破",
  "limit": 200,
  "add_index": 1,
  "upstream_status": 200,
  "fetched_at": "2026-03-12T15:30:00+08:00",
  "upstream_raw": { "..." : "上游返回的原始 JSON" },
  "items": [
    {
      "symbol": "600016.SH",
      "code": "600016",
      "market": "SH",
      "name": "民生银行",
      "last": 3.99,
      "change_percent": 0.50,
      "raw": { "..." : "对应单行的上游原始字段" }
    }
  ]
}
```

说明：

- `source`：固定为 `"mall.95579.com"`。
- `strategy`：使用的预设策略 ID（若通过 `q` 调用则可能为 `null`）。
- `query`：最终发送给上游的中文条件字符串。
- `limit` / `add_index`：与请求参数一致。
- `upstream_status`：上游 HTTP 状态码。
- `fetched_at`：本服务发起请求的时间（ISO8601，北京时间）。
- `upstream_raw`：上游返回的原始 JSON 或文本。
- `items`：从 `upstream_raw.results.datas` 中归一化整理出的股票列表：
  - `symbol`：完整代码（含市场后缀，如 600016.SH）。
  - `code`：纯代码（600016）。
  - `market`：市场后缀（SH / SZ / BJ 等）。
  - `name`：股票简称。
  - `last`：最新价（float）。
  - `change_percent`：最新涨跌幅（float，百分比数值，如 0.5 ≈ 上涨 0.5%）。
  - `raw`：上游该行的完整原始字段，便于后续按需扩展（如 PB/PE 排名、概念解析等）。

---

## 七、贵金属实时价格 API（/api/v1/realtime/precious-metals）

服务提供**贵金属实时价格**接口，从黄金价格网拉取伦敦金、伦敦银、铂金、钯金、黄金T+D、白银T+D 等最新报价。该接口**不落库**，每次请求实时拉取。

- 路径：`GET /api/v1/realtime/precious-metals`
- 数据来源：`http://res.huangjinjiage.com.cn/jin.js`（黄金价格网）
- 特点：
  - 与 workspace 贵金属简报技能同源，字段结构一致；
  - 支持按产品键筛选返回品种。

### 7.1 请求参数

- `products`（可选，字符串）：
  - 逗号分隔的产品键。为空时返回默认 6 种：伦敦金、伦敦银、铂金、钯金、黄金T+D、白银T+D。
  - 可选键：`hf_XAU`（伦敦金）、`hf_XAG`（伦敦银）、`hf_XPT`（铂金）、`hf_XPD`（钯金）、`hf_GC`（纽约黄金）、`hf_SI`（纽约白银）、`gds_AUTD`（黄金T+D）、`gds_AGTD`（白银T+D）。
  - 示例：`?products=hf_XAU,hf_XAG` 仅返回伦敦金、伦敦银。

### 7.2 响应结构

```json
{
  "success": true,
  "source": "黄金价格网",
  "timestamp": "2026-03-15T12:00:00+08:00",
  "total_products": 6,
  "items": [
    {
      "product_key": "hf_XAU",
      "name": "伦敦金",
      "type": "现货黄金",
      "unit": "美元/盎司",
      "current_price": 5021.27,
      "open_price": 5079.25,
      "high_price": 5021.27,
      "low_price": 5021.88,
      "bid_price": 5128.41,
      "ask_price": 5009.59,
      "last_close": 5079.25,
      "settlement": 5075.98,
      "update_time": "04:55:00",
      "date": "2026-03-14",
      "change": -57.98,
      "change_percent": -1.14
    }
  ],
  "data": {
    "hf_XAU": { "product_key": "hf_XAU", "name": "伦敦金", ... },
    "hf_XAG": { ... }
  }
}
```

字段说明：

- `success`：是否拉取成功；失败时含 `error`、`detail`。
- `source`：固定为「黄金价格网」。
- `timestamp`：本服务生成响应时间（北京时间）。
- `items`：产品列表，每项含 `product_key`、`name`、`type`、`unit`、`current_price`、`open_price`、`high_price`、`low_price`、`bid_price`、`ask_price`、`last_close`、`settlement`、`update_time`、`date`、`change`、`change_percent`（有开盘价时才有涨跌）。
- `data`：以产品键为 key 的字典，内容与 `items` 中对应项一致，便于按键查找。
