# 选股通全（选股宝池子）数据源 — 完整方案

本文档为「盘中实时 → 选股通全」第三块数据源的实现方案，供确认后开发。

---

## 1. 目标与范围

- **数据源**：选股宝 flash-api（`https://flash-api.xuangubao.cn/`），对应 WzSLinker 入口「盘中实时 → 选股通全」。
- **主数据**：按日的 **7 个个股池**（涨停、炸板、昨涨停、强势股、跌停、新股、次新），每个池为股票列表 + 涨跌幅/封板/上榜理由等。
- **不做**：市场指标折线、板块列表的抓取与落库（可后续按需扩展）。

---

## 2. 数据模型

### 2.1 原始接口

- **接口**：`GET https://flash-api.xuangubao.cn/api/pool/detail?pool_name={type}&date={YYYY-MM-DD}`  
  - 当日可不传 `date`；历史日必传 `date`。
- **7 个 pool_name**：`limit_up` | `limit_up_broken` | `yesterday_limit_up` | `super_stock` | `limit_down` | `new_stock` | `nearly_new`。
- **返回**：`code: 20000`，`data` 为数组，每项字段见 `wzslinker-data-guide.md` 3.5 节（如 `symbol`、`stock_chi_name`、`price`、`change_percent`、`limit_up_days`、`surge_reason` 等）。

### 2.2 落盘格式（JSON）

- **目录**：`data/xuangubao_pool/`
- **文件**：`YYYY-MM-DD.json`，单日一个文件。
- **结构**：
```json
{
  "date": "2026-03-11",
  "crawl_ts": "2026-03-11T10:30:00+08:00",
  "pools": {
    "limit_up": [ { "symbol": "001260.SZ", "stock_chi_name": "坤泰股份", ... } ],
    "limit_up_broken": [ ... ],
    "yesterday_limit_up": [ ... ],
    "super_stock": [ ... ],
    "limit_down": [ ... ],
    "new_stock": [ ... ],
    "nearly_new": [ ... ]
  }
}
```
- 每个池内为接口返回的原始对象数组（保留完整字段便于后续扩展）。

### 2.3 数据库表结构（SQLite）

- **单表**：`xuangubao_pool`
- **语义**：每行 = 某日、某池、一只股票的一条记录。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 自增主键 |
| date | TEXT | 日期 YYYY-MM-DD |
| pool_name | TEXT | 池类型：limit_up / limit_up_broken / yesterday_limit_up / super_stock / limit_down / new_stock / nearly_new |
| symbol | TEXT | 股票代码，如 001260.SZ |
| stock_chi_name | TEXT | 股票简称 |
| price | REAL | 最新价 |
| change_percent | REAL | 涨跌幅（小数，如 0.1 表示 10%） |
| limit_up_days | INTEGER | 连板天数 |
| break_limit_up_times | INTEGER | 开板次数 |
| first_limit_up | INTEGER | 首次封板时间戳（秒），可选 |
| last_limit_up | INTEGER | 最后封板时间戳（秒），可选 |
| surge_reason | TEXT | 上榜理由（来自 surge_reason.stock_reason 或 related_plates），可存 JSON 或拼接字符串 |
| rank | INTEGER | 池内序号（从 0 起） |
| raw_json | TEXT | 原始接口单条 JSON，可选 |
| created_at | TEXT | 写入时间 ISO8601 |

- **索引**：`(date, pool_name)`、`(date, symbol)`、`(symbol, date)`，便于按日、按池、按股票查询。

---

## 3. 抓取脚本

- **脚本名**：`crawl_xuangubao_pool.py`
- **用法**：
  - `python3 crawl_xuangubao_pool.py --date 2026-03-11`：抓取指定日期的 7 个池。
  - `python3 crawl_xuangubao_pool.py --date 2026-03-11 --no-verify-ssl`：跳过 SSL 校验（与现有爬虫一致）。
- **逻辑**：
  1. 对 7 个 `pool_name` 依次请求 `api/pool/detail?pool_name=xxx&date=YYYY-MM-DD`（当日可不带 date）。
  2. 合并为上述落盘 JSON，写入 `data/xuangubao_pool/YYYY-MM-DD.json`。
  3. 调用 db 层「按日+池」写入/替换函数，同步写入表 `xuangubao_pool`（先按 date+pool_name 删除该日该池再批量 INSERT，保证幂等）。
- **请求间隔**：每次请求间隔 ≥2 秒，避免对选股宝造成压力。
- **错误处理**：单池失败可打日志并继续其他池；全部失败则非零退出。

---

## 4. 同步与查询（DB）

- **同步**：由抓取脚本在写 JSON 后**直接写 DB**，不再单独提供「仅从 JSON 同步」脚本（与优品题材一致）；保留 JSON 用于备份与重放。
- **db.py 新增**：
  - 建表：在 `SCHEMA_SQL` 中增加 `xuangubao_pool` 表及索引。
  - `upsert_xuangubao_pool_day(date_str, pools_dict)`：按日替换 7 个池的数据（先 DELETE 该 date 下所有行，再批量 INSERT）。
  - `list_xuangubao_pool_dates()`：返回已有数据的日期列表。
  - `list_xuangubao_pool_by_date(date_str, pool_name=None)`：按日查询；若指定 `pool_name` 只返回该池，否则返回 `{ "date": date, "pools": { "limit_up": [...], ... } }` 结构（与前端展示一致）。
  - `search_xuangubao_pool(keyword, limit=100)`：按股票代码、股票名、上榜理由（surge_reason）模糊匹配，返回带 date、pool_name 的列表。

---

## 5. 数据源注册（sources.py）

- **source_id**：`xuangubao_pool`
- **名称**：选股通全
- **描述**：选股宝盘中涨跌池（涨停/炸板/昨涨停/强势股/跌停/新股/次新），支持按日、按池、关键词检索。
- **handlers**：
  - `list_dates` → `list_xuangubao_pool_dates`
  - `list_by_date(date)` → `list_xuangubao_pool_by_date(date)`（返回全部池）
  - `list_by_date(date, pool_name)`：若 API 支持可选参数 pool_name，则 list 接口带 `?pool_name=limit_up` 等；否则前端拿到全量后按池过滤。
  - `search(keyword, limit)` → `search_xuangubao_pool`
  - `list_premarket` → 返回 []（不适用）
  - `get_by_id`：可不提供或返回单条记录（按 id 查一条池内记录，可选）。
  - `count_by_date(date)`：返回该日总条数（7 个池合计）。

为兼容现有 API，`list_by_date` 只接受 `date`；**按池筛选**有两种实现方式二选一：

- **方案 A**：API 增加可选参数 `pool_name`，如 `GET /api/v1/sources/xuangubao_pool/list?date=2026-03-11&pool_name=limit_up`，由后端只返回该池。
- **方案 B**：不增加参数，前端请求 `list?date=xxx` 拿到全量，在前端按「池类型」下拉过滤。

**建议采用方案 A**（后端支持 `pool_name`），减少前端一次拉取数据量，且与「按日+按池」的查询习惯一致。

---

## 6. 定时任务（cron_store）

- 在 `SOURCE_COMMANDS` 中增加：`"xuangubao_pool": ["python3", "crawl_xuangubao_pool.py"]`。
- 执行时需传日期：**当日**用 `datetime.now()` 的日期；若 cron 在盘中跑，可用当日；若盘后补历史，需支持 `--date`。当前约定：定时任务执行时**不传参**，脚本内默认抓取「当日」；若需补历史，用户手动执行 `crawl_xuangubao_pool.py --date YYYY-MM-DD`。
- 推荐 cron：`0 9,15 * * 1-5`（交易日 9:00、15:00 各一次）或按需调整。

---

## 7. API 层（api_routes）

- 现有路由已按 `source_id` 分发，只需 sources 注册即可。
- 若采用**方案 A**，需在 `list` 接口中支持可选查询参数 `pool_name`（仅当 source_id 为 `xuangubao_pool` 时生效），并传给 handler。

---

## 8. 前端（static）

- **数据源下拉**：新增「选股通全」，选后与同花快讯、优品题材并列。
- **快讯检索 Tab**：
  - 选「选股通全」时，Tab 文案改为「**池子检索**」；关键词 placeholder 改为「输入股票名/代码/上榜理由」。
  - 保留「题材日期」那一行的逻辑改为「**池子日期**」+ 日期选择器 +「**池类型**」下拉（7 个选项：涨停 / 炸板 / 昨涨停 / 强势股 / 跌停 / 新股 / 次新）+ 按钮「**按日查询**」。点击后请求 `list?date=xxx&pool_name=xxx`（或 list 后前端过滤）。
- **盘前快讯 Tab**：选「选股通全」时禁用（与优品题材一致）。
- **检索结果展示**：选股通全的 list 结果为「按池的股票列表」，每条展示：日期、池类型、代码、简称、涨跌幅、连板、上榜理由等；search 结果为匹配到的记录列表，同样展示日期、池类型、股票、理由等。展示形式可为表格或卡片，与优品题材的「题材卡片」区分开，用「池子+股票行」列表即可。

---

## 9. CLI 查询（可选）

- **脚本**：`query_xuangubao_pool.py`
- **子命令**：
  - `dates`：已有数据日期列表。
  - `list 2026-03-11 [pool_name]`：按日列出，可选只输出某池。
  - `search 关键词 --limit 50`：关键词检索。
- 与 `query_yp_topic.py` 风格一致，便于命令行排查与脚本调用。

---

## 10. 文档与测试

- **wzslinker-data-guide.md**：已补充 3.5 节接口说明；在「抓取与落库」处增加「选股通全」爬虫与表说明。
- **docs/WEBUI.md**：新增「选股通全」说明（分类、池子检索、按日按池查询、定时任务示例）。
- **data/README.md**：增加 `data/xuangubao_pool/` 目录及表 `xuangubao_pool` 说明。
- **测试**：`tests/test_db.py` 中可增加 `xuangubao_pool` 表存在性及 `list_dates`/`list_by_date` 的简单测试；若有 `query_xuangubao_pool.py`，可加 CLI 的 smoke test。

---

## 11. 实现顺序建议

1. **db.py**：表结构 + `upsert_xuangubao_pool_day`、`list_xuangubao_pool_dates`、`list_xuangubao_pool_by_date`、`search_xuangubao_pool`。
2. **crawl_xuangubao_pool.py**：请求 7 池、写 JSON、调 db 写入。
3. **sources.py**：注册 `xuangubao_pool`，实现 handlers（含 list_by_date 支持 pool_name 的语义）。
4. **api_routes**：list 接口支持可选 `pool_name`（仅 xuangubao_pool）。
5. **前端**：数据源切换时的文案与「池子日期+池类型+按日查询」、检索结果渲染。
6. **cron_store**：SOURCE_COMMANDS 增加 xuangubao_pool；定时任务 Tab 中可选该分类。
7. **query_xuangubao_pool.py**（可选）、文档与测试。

---

## 12. 小结

| 项目 | 内容 |
|------|------|
| 数据来源 | 选股宝 flash-api，7 个 pool（涨停/炸板/昨涨停/强势股/跌停/新股/次新） |
| 落盘 | `data/xuangubao_pool/YYYY-MM-DD.json` |
| 库表 | `xuangubao_pool`（date + pool_name + symbol + 常用字段 + surge_reason + rank） |
| 抓取 | `crawl_xuangubao_pool.py --date YYYY-MM-DD`，写 JSON + 写 DB |
| 查询 | 按日、按日+池、关键词检索 |
| 前端 | 选股通全 → 池子检索 + 池子日期 + 池类型 + 按日查询；盘前禁用 |
| 定时 | SOURCE_COMMANDS 映射，cron 示例 9:00/15:00 交易日 |

确认后按上述顺序实现即可。
