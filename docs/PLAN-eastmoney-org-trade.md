# 机构买卖（东财）数据源 — 完整方案

本文档为「盘中实时 → 机构买卖」数据源的分析与实现方案，供决策后开发。

---

## 一、页面与数据来源分析

### 1.1 入口

- **站点**：WzSLinker 盘中实时（`004盘中实时.html`）→ **机构买卖**。
- **页面**：`004I东财机构买卖(表).html`  
  URL：`https://wzslinker.hrfocus.top/companys/004I东财机构买卖(表).html`
- **数据来源**：**东方财富 datacenter 接口**（`datacenter-web.eastmoney.com`），页面内通过 jQuery 请求同一接口，非 iframe。

### 1.2 接口

| 项目 | 说明 |
|------|------|
| **地址** | `GET https://datacenter-web.eastmoney.com/api/data/v1/get` |
| **参数** | 见下表 |
| **鉴权** | 当前直接请求可返回数据，无需 Cookie/Referer；若后续被限可加 Referer: `https://data.eastmoney.com/` |

**主要请求参数：**

| 参数 | 值 | 说明 |
|------|-----|------|
| reportName | RPT_ORGANIZATION_TRADE_DETAILS | 报表名（机构买卖明细） |
| sortColumns | NET_BUY_AMT,TRADE_DATE,SECURITY_CODE | 排序：净买入额、日期、代码 |
| sortTypes | -1,-1,1 | 降序、降序、升序 |
| pageSize | 5000 | 单页条数（单日约几十至上百条，5000 足够） |
| pageNumber | 1 | 页码 |
| columns | ALL | 返回全部列 |
| source | WEB / client | WEB |
| filter | (TRADE_DATE>='YYYY-MM-DD') | 交易日期过滤，页面用变量 `tt` 拼日期 |

**单日精确**：若需「仅当日」可再加 `TRADE_DATE<'YYYY-MM-DD+1'`（部分环境支持）；当前用 `TRADE_DATE>='date'` 即可，返回均为该日数据（`TRADE_DATE` 为 `YYYY-MM-DD 00:00:00`），按日期落库时取 `date` 维度即可。

### 1.3 返回结构

- **根**：`{ "version": "...", "result": { "pages": N, "data": [ ... ] } }`。
- **result.data**：数组，每项为一条「机构买卖」记录，主要字段：

| 字段 | 类型 | 说明 |
|------|------|------|
| SECUCODE | string | 带市场代码，如 002281.SZ |
| SECURITY_CODE | string | 6 位代码 |
| SECURITY_NAME_ABBR | string | 股票简称 |
| TRADE_DATE | string | 交易日期，如 2026-03-10 00:00:00 |
| CLOSE_PRICE | number | 收盘价 |
| CHANGE_RATE | number | 涨跌幅（%） |
| BUY_TIMES / SELL_TIMES | number | 买入/卖出次数 |
| BUY_AMT / SELL_AMT | number | 买入/卖出金额（元） |
| NET_BUY_AMT | number | 净买入额（元） |
| ACCUM_AMOUNT | number | 成交总额等 |
| RATIO | number | 占比等 |
| TURNOVERRATE | number | 换手率（%） |
| FREECAP | number | 流通市值（亿） |
| EXPLANATION | string | 上榜原因，如「日涨幅偏离值达到7%的前5只证券」 |
| MARKET | string | 市场，如 深市/沪市 |
| BUY_COUNT / SELL_COUNT | number | 买入/卖出机构家数 |

实测单日（如 2026-03-10）约 1 页、约 74 条，无需分页即可拉全。

---

## 二、实现方案概要

### 2.1 目标与范围

- **数据源名称**：机构买卖（东财）
- **source_id**：`eastmoney_org_trade`
- **主数据**：按**交易日期**维度的机构买卖明细列表（每行一只股票当日机构买卖净额、买卖额、涨跌幅、上榜原因等）。
- **不做**：历史多日一次拉取、导出 Excel 等；仅做「按日抓取 + 落盘 + 落库 + 按日/关键词查询」。

### 2.2 数据模型

#### 2.2.1 落盘格式（JSON）

- **目录**：`data/eastmoney_org_trade/`
- **文件**：`YYYY-MM-DD.json`，单日一个文件。
- **结构示例**：
```json
{
  "date": "2026-03-10",
  "crawl_ts": "2026-03-10T16:00:00+08:00",
  "total": 74,
  "items": [
    {
      "SECUCODE": "002281.SZ",
      "SECURITY_NAME_ABBR": "光迅科技",
      "SECURITY_CODE": "002281",
      "TRADE_DATE": "2026-03-10 00:00:00",
      "CLOSE_PRICE": 86.16,
      "CHANGE_RATE": 9.9962,
      "BUY_AMT": 373643682.5,
      "SELL_AMT": 127970662.06,
      "NET_BUY_AMT": 245673020.44,
      "EXPLANATION": "日涨幅偏离值达到7%的前5只证券",
      "MARKET": "深市",
      ...
    }
  ]
}
```
- `items` 为接口返回的 `result.data`（可保留全部字段便于扩展）。

#### 2.2.2 数据库表结构（SQLite）

- **单表**：`eastmoney_org_trade`
- **语义**：每行 = 某交易日的机构买卖一条记录（一只股票一日一条）。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 自增主键 |
| date | TEXT | 交易日期 YYYY-MM-DD（由 TRADE_DATE 解析） |
| secucode | TEXT | 如 002281.SZ |
| security_code | TEXT | 6 位代码 |
| security_name_abbr | TEXT | 股票简称 |
| close_price | REAL | 收盘价 |
| change_rate | REAL | 涨跌幅（%） |
| buy_amt | REAL | 买入金额（元） |
| sell_amt | REAL | 卖出金额（元） |
| net_buy_amt | REAL | 净买入额（元） |
| explanation | TEXT | 上榜原因 |
| market | TEXT | 市场 |
| buy_count | INTEGER | 买入机构家数（可选） |
| sell_count | INTEGER | 卖出机构家数（可选） |
| rank | INTEGER | 当日按净买入排序序号（从 0 起） |
| raw_json | TEXT | 原始接口单条 JSON（可选） |
| created_at | TEXT | 写入时间 ISO8601 |

- **索引**：`(date)`、`(date, secucode)`、`(secucode, date)`，便于按日、按股票、按日期范围查询。

### 2.3 抓取脚本

- **脚本名**：`crawl_eastmoney_org_trade.py`
- **用法**：
  - `python3 crawl_eastmoney_org_trade.py --date 2026-03-10`：抓取指定交易日。
  - 不传 `--date` 时默认**当日**（与选股通全一致，便于定时任务）。
  - 支持 `--no-verify-ssl`。
- **逻辑**：
  1. 请求东财接口一次，`filter=(TRADE_DATE>='YYYY-MM-DD')`，pageSize=5000，pageNumber=1。
  2. 解析 `result.data`，若存在多页可循环 pageNumber（当前单日一页即可）。
  3. 写入 `data/eastmoney_org_trade/YYYY-MM-DD.json`。
  4. 调用 db 层「按日替换」函数：先 DELETE 该 date，再批量 INSERT（幂等）。
- **请求头**：建议加 `User-Agent`；若遇 403 可加 `Referer: https://data.eastmoney.com/`。
- **频率**：与现有爬虫一致，避免高频；定时建议盘中或盘后 1 次（如 15:30），或与业务约定。

### 2.4 同步与查询（DB）

- **同步**：由抓取脚本在写 JSON 后**直接写 DB**，不单独做「仅从 JSON 同步」脚本。
- **db.py 新增**：
  - 在 `SCHEMA_SQL` 中增加 `eastmoney_org_trade` 表及索引。
  - `upsert_eastmoney_org_trade_day(date_str, items)`：按日替换（DELETE + INSERT）。
  - `list_eastmoney_org_trade_dates()`：已有数据日期列表。
  - `list_eastmoney_org_trade_by_date(date_str)`：按日返回列表（转为统一 dict 字段名，如 symbol/name/net_buy_amt）。
  - `search_eastmoney_org_trade(keyword, limit)`：按股票代码、简称、上榜原因（explanation）模糊匹配。

### 2.5 数据源注册（sources.py）

- **source_id**：`eastmoney_org_trade`
- **名称**：机构买卖（东财）
- **描述**：东方财富机构买卖明细，按交易日的净买入排序，支持按日、关键词检索。
- **handlers**：`list_dates`、`list_by_date`、`list_by_date_or_range`、`search`、`count_by_date`；`list_premarket` / `get_latest` 可返回空或简单适配。

### 2.6 定时任务（cron_store）

- `SOURCE_COMMANDS` 增加：`"eastmoney_org_trade": ["python3", "crawl_eastmoney_org_trade.py"]`。
- 执行时不传参，脚本内默认抓取**当日**。
- 推荐 cron：盘后一次即可，如 `30 15 * * 1-5`（交易日 15:30），或按需与「选股通全」错开。

### 2.7 API 与前端

- **API**：沿用现有 `/api/v1/sources/{id}/list?date=`、`/search?q=` 等，无需新参数。
- **前端**：
  - 数据源下拉增加「机构买卖（东财）」。
  - 选该源时：第一个 Tab 为「机构买卖检索」；placeholder「输入股票名/代码/上榜原因」；保留「日期 + 按日查询」一行（同优品题材/选股通全的「按日期查询」模式）；盘前快讯 Tab 禁用。
  - 结果展示：列表/卡片，展示日期、代码、简称、净买入额、涨跌幅、上榜原因等。

### 2.8 CLI（可选）

- **脚本**：`query_eastmoney_org_trade.py`
- **子命令**：`dates`、`list 2026-03-10`、`search 关键词 --limit 50`。

### 2.9 文档与测试

- **wzslinker-data-guide.md**：新增「机构买卖（东财）」小节，接口 URL、参数、返回字段、抓取与落库说明。
- **docs/WEBUI.md**：机构买卖（东财）分类、检索与按日查询、定时任务示例。
- **data/README.md**：`data/eastmoney_org_trade/` 与表 `eastmoney_org_trade` 说明。
- **测试**：`tests/test_db.py` 中增加表存在性、`upsert` + `list_by_date` + `list_dates` 的简单测试。

---

## 三、实现顺序建议

1. **db.py**：表结构 + `upsert_eastmoney_org_trade_day`、`list_eastmoney_org_trade_dates`、`list_eastmoney_org_trade_by_date`、`search_eastmoney_org_trade`、`count_eastmoney_org_trade_by_date`。
2. **crawl_eastmoney_org_trade.py**：请求东财接口、写 JSON、调 db 写入。
3. **sources.py**：注册 `eastmoney_org_trade` 及 handlers。
4. **前端**：数据源切换时的文案、按日查询、结果展示（机构买卖行/卡片）。
5. **cron_store**：`SOURCE_COMMANDS` 增加 `eastmoney_org_trade`。
6. **query_eastmoney_org_trade.py**（可选）、文档与测试。

---

## 四、小结表

| 项目 | 内容 |
|------|------|
| 数据来源 | 东方财富 datacenter，RPT_ORGANIZATION_TRADE_DETAILS |
| 入口 | 盘中实时 → 机构买卖（004I东财机构买卖(表).html） |
| 落盘 | `data/eastmoney_org_trade/YYYY-MM-DD.json` |
| 库表 | `eastmoney_org_trade`（date + 代码/简称/净买额/买卖额/涨跌幅/上榜原因等） |
| 抓取 | `crawl_eastmoney_org_trade.py --date YYYY-MM-DD`，写 JSON + 写 DB |
| 查询 | 按日、关键词（代码/简称/上榜原因） |
| 前端 | 机构买卖（东财）→ 机构买卖检索 + 日期 + 按日查询；盘前禁用 |
| 定时 | 建议盘后 1 次，如 `30 15 * * 1-5` |

确认后可按上述顺序实现。
