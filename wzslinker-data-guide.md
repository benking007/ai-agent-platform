# WzSLinker 财经站数据获取说明

## 1. 站点与数据来源概览

- **站点**：https://wzslinker.hrfocus.top/
- **性质**：信息聚合页，通过 iframe / 直连第三方 API 展示数据，本身不提供独立 API。
- **你关心的入口**：
  - **盘前快讯**：站点导航里没有单独名为「盘前快讯」的页面；**盘前资讯**（`001盘前资讯.html`）下的 **同花快讯** 即为同花顺财经快讯，盘前、盘中通用，可通过时间筛选得到「盘前」快讯。
  - **同花快讯**：对应页面 `001D同花顺财经快讯.html`，数据来自**同花顺官方接口**。
  - **选股通全**：**盘中实时**（`004盘中实时.html`）下的 **选股通：盘中涨跌（全）**（`004B选股通：盘中涨跌（全）.html`），数据来自**选股宝（xuangubao）flash-api**，非 iframe，页面内直接请求 `https://flash-api.xuangubao.cn/`。
  - **机构买卖（东财）**：**盘中实时**（`004盘中实时.html`）下的 **机构买卖**（`004I东财机构买卖(表).html`），数据来自**东方财富 datacenter 接口**（`datacenter-web.eastmoney.com`）。
  - **情绪为王 → 异动解读**：对应页面 `002F严重异动/异动解读(定)A.html`，前端使用选股宝 `limit_up` 涨停池接口，并在本地通过 `surge_reason` 字段生成文本解读。

## 2. 同花快讯数据接口（可直接用）

| 项目 | 说明 |
|------|------|
| **接口地址** | `https://news.10jqka.com.cn/app/flash/flashnews/v1/list` |
| **请求方式** | GET |
| **必带请求头** | 需带 `Referer: https://wzslinker.hrfocus.top/`（或同花顺本站），否则易返回 403 |
| **参数** | `seq=0`（首次为 0，分页用上次返回的最大 seq）、`tagId=-21101`（综合快讯） |

### 返回结构（节选）

- `status_code`: 0 表示成功  
- `data.list`: 快讯列表，每条主要字段：
  - `id`, `seq`：id 与序列号（分页用 seq）
  - `title`：标题
  - `summary`：摘要
  - `createTime` / `updateTime`：Unix 时间戳（秒）
  - `url` / `appUrl`：详情页
  - `stocks`：相关股票 [{ stockCode, name, stockMarket }]
  - `fields`：相关板块 [{ name, fieldCode, fieldMarket }]
  - `tags`：标签如 A股/港股/美股/异动

### 获取「盘前」快讯

- 同一条接口既包含盘前也包含盘中快讯，**盘前**可自行按时间过滤：例如只保留 `createTime` 在当日 9:30 之前的记录（需结合本地或交易所时区换算）。

## 3. 其他盘前资讯页的数据来源

`001盘前资讯.html` 中多为**第三方 iframe**，数据不在 WzSLinker 本站，例如：

- 东财云图：`https://quote.eastmoney.com/stockhotmap/`
- 大盘云图：`https://dapanyuntu.com/`
- 同花快讯：见上，同花顺 API
- 财联社等：各自站点，需单独分析其页面或接口

若需这些站点的数据，需要分别对目标站抓取或找其公开 API，与 WzSLinker 仅作为导航/聚合无关。

### 3.5 盘中实时 - 选股通全（选股宝 flash-api）

- **入口**：盘中实时 → 选股通全，页面文件 `004B选股通：盘中涨跌（全）.html`。
- **数据来源**：选股宝 **flash-api**（`https://flash-api.xuangubao.cn/`），页面内用 JavaScript 直接请求，无需 iframe。接口可直接用，当前未发现需鉴权或 Referer。

#### 1）个股池（涨跌榜）

| 项目 | 说明 |
|------|------|
| **接口** | `GET https://flash-api.xuangubao.cn/api/pool/detail` |
| **参数** | `pool_name`（见下表）、`date`（可选，历史日 YYYY-MM-DD；当日可不传） |
| **返回** | `code: 20000` 为成功，`data` 为对象数组，每项为一只股票。 |

**pool_name 与页面 Tab 对应：**

| pool_name | 页面 Tab |
|-----------|----------|
| `limit_up` | 🚀涨停 |
| `limit_up_broken` | 💥炸板 |
| `yesterday_limit_up` | 📅昨涨停 |
| `super_stock` | 📈强势股 |
| `limit_down` | 📉跌停 |
| `new_stock` | 🆕新股 |
| `nearly_new` | 🎯次新 |

**单条股票主要字段（按接口返回）：**

- `symbol`（如 001260.SZ）、`stock_chi_name`、`price`、`change_percent`（小数，如 0.1 表示 10%）
- `buy_lock_volume_ratio`、`turnover_ratio`、`non_restricted_capital`（流通市值，元）
- `first_limit_up` / `last_limit_up` / `last_break_limit_up` 等（Unix 秒时间戳）
- `limit_up_days`、`break_limit_up_times`、`yesterday_limit_up_days` 等
- `surge_reason`：`stock_reason`（上榜理由）、`related_plates`（相关板块，含 `plate_name`、`plate_reason`）

#### 2）市场指标（折线）

- **接口**：`GET https://flash-api.xuangubao.cn/api/market_indicator/line`
- **参数**：`fields`（见下）、`date=YYYY-MM-DD`
- **返回**：`data` 为时间序列数组，每点含 `timestamp` 及对应指标值。

| fields | 含义 |
|--------|------|
| `market_temperature` | 市场热度 |
| `rise_count,fall_count` | 涨跌对比 |
| `limit_up_count,limit_down_count` | 涨跌停对比 |
| `yesterday_limit_up_avg_pcp` | 昨日涨停今表现 |
| `limit_up_broken_ratio` | 炸板率 |

#### 3）板块列表

- **接口**：`GET https://flash-api.xuangubao.cn/api/surge_stock/plates`
- **参数**：`date` 为 **Unix 时间戳（秒）**，非 YYYY-MM-DD（该接口若传日期字符串会报错，需用当日某时刻的 timestamp）。

**抓取与落库建议：**

- 以「个股池」为主：按日 + 按 `pool_name` 抓取 7 个池，存为「日期 + 池类型」维度，便于按日、按涨停/炸板/跌停等检索。
- 市场指标、板块可按需抓取；若落库，指标可存时间序列表，板块可存简表（日期 + 板块名/原因等）。
- 请求频率建议与同花快讯类似，避免高频请求。

**本项目实现**：`crawl_xuangubao_pool.py` 按日抓取 7 池，写入 `data/xuangubao_pool/YYYY-MM-DD.json` 并同步到表 `xuangubao_pool`；查询见 `query_xuangubao_pool.py` 与前端「选股通全」分类，详见 `data/README.md`、`docs/WEBUI.md`。

### 3.6 盘中实时 - 情绪为王：异动解读

- **入口**：盘中实时 → 情绪为王 → 异动解读（`002F严重异动/异动解读(定)A.html`）。
- **数据来源**：选股宝 `limit_up` 涨停池接口：
  - `GET https://flash-api.xuangubao.cn/api/pool/detail?pool_name=limit_up&date=YYYY-MM-DD`
- **主要字段复用**：
  - `symbol` / `stock_chi_name`：股票代码 / 名称；
  - `change_percent`：涨跌幅；
  - `last_limit_up`：最近涨停时间戳，用于排序与展示时间；
  - `m_days_n_boards_days` / `m_days_n_boards_boards`：连板天数/板数；
  - `surge_reason.stock_reason`：个股层面的异动解读；
  - `surge_reason.related_plates[*].plate_name/plate_reason`：板块名称与板块异动解读。

**本项目实现**：

- `crawl_emo_mover_interpret.py`：
  - 直接调用上游 `limit_up` 接口（按日）；
  - 按 `last_limit_up` 降序排序；
  - 过滤 ST 个股，与前端表现一致；
  - 将 `stock_reason` + 所有 `plate_reason` + 连板信息组合成一条「异动解读正文」，并将 `plate_name` 写入标签数组。
- 数据落盘：
  - `data/emo_mover_interpret/YYYY-MM-DD.json`；
- 入库：
  - `emo_mover_interpret` 表（见 `docs/DATABASE.md`：情绪异动解读）。
- 查询与展示：
  - HTTP：`GET /api/v1/sources/emo_mover_interpret/dates|list|search`（见 `docs/DB-API.md`）；
  - Web：前端分类「情绪异动解读」，支持按日期按钮与关键词检索（见 `docs/WEBUI.md`）。

## 4. 使用注意

- **合规与版权**：数据来源于同花顺等第三方，仅建议个人学习、复盘使用，勿用于商业、再分发或高频请求。
- **风控**：请求频率不宜过高，建议间隔 ≥10 秒，避免对对方服务器造成压力。
- **稳定性**：第三方接口与参数可能变更，若失效需重新抓包或查看页面请求。

## 5. 同花快讯爬虫与本地存储（推荐）

- **增量爬虫**：`crawl_ths_flash.py`  
  - 按日期写入 `data/ths_flash/YYYY-MM-DD.json`，每日一个文件。  
  - 状态保存在 `data/ths_flash/state.json`（`last_crawl_date`），每次从上一次日期起抓增量，合并时按 `id` 去重，保证文件内无重复。

- **用法**：
  ```bash
  python3 crawl_ths_flash.py                  # 日常增量抓取
  python3 crawl_ths_flash.py --init-days 7    # 首次或回填：从 7 天前起抓
  python3 crawl_ths_flash.py --no-verify-ssl  # 本地 SSL 异常时使用
  ```

- **数据目录说明**：见 `data/README.md`。

## 6. 一次性示例脚本

见同目录下 `fetch_ths_flash.py`：单次请求同花快讯接口、解析 JSON、可选按时间筛盘前并打印（不落盘）。

## 7. 数据库与查询接口（SQLite）

抓取得到的 JSON 可导入 SQLite，便于按日期、盘前、关键词等查询。

### 7.1 数据库与同步

- **库文件**：默认 `data/fin_data.db`（可通过 `sync_to_db.py --db` 指定）。
- **建表与同步**：
  ```bash
  python3 sync_to_db.py --init        # 首次：建表并同步 data/ths_flash/*.json
  python3 sync_to_db.py               # 日常：仅同步（增量覆盖）
  python3 sync_to_db.py --date 2026-03-11   # 只同步指定日期
  ```

### 7.2 命令行查询（同花快讯，不依赖 FastAPI）

```bash
python3 query_api.py dates                       # 已有数据日期列表
python3 query_api.py list 2026-03-11             # 按日期查询
python3 query_api.py range 2026-03-10 2026-03-11 # 日期范围
python3 query_api.py premarket 2026-03-11        # 当日盘前快讯（9:30 前）
python3 query_api.py search 原油 --limit 10      # 关键词搜索
python3 query_api.py latest --limit 20           # 最新 N 条
python3 query_api.py get 4072827                 # 按 id 查单条
```

### 7.3 HTTP 查询服务（可选）

需安装：`pip install fastapi uvicorn`（见 `requirements.txt`）。

```bash
python3 -m uvicorn query_api:app --reload --host 0.0.0.0 --port 8000
```

接口示例（老接口，仅对应同花快讯）：

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/flash?date=2026-03-11` | 按日期查询 |
| GET | `/flash?start=2026-03-10&end=2026-03-11` | 日期范围 |
| GET | `/flash/premarket?date=2026-03-11` | 盘前快讯 |
| GET | `/flash/search?q=原油&limit=20` | 关键词搜索 |
| GET | `/flash/latest?limit=20` | 最新 N 条 |
| GET | `/flash/{id}` | 按 id 查单条 |
| GET | `/flash/meta/dates` | 已有日期列表 |
| GET | `/flash/meta/count?date=2026-03-11` | 某日条数 |

若要同时查询快讯 / 题材 / 池子 / 机构买卖等多源数据，推荐使用统一的：

- `GET /api/v1/sources` 列出所有源；
- `GET /api/v1/sources/{id}/search|list|premarket|dates` 等接口，详见 `docs/DB-API.md` 与 `docs/WEBUI.md`。

**OpenClaw 技能**：由 Agent 查询时，技能位于工作区 `workspace/skills/`：优先使用 **fin-data-index**（导引）或按场景使用 fin-data-flash、fin-data-topic、fin-data-pool、fin-data-org-trade、fin-data-emo-mover、fin-data-popular、fin-data-realtime-quotes、fin-data-realtime-conditions 共 8 个子技能；**fin-data-query** 为兼容入口。技能树与子记忆索引见工作区记忆 `memory_projects/fin_data/README.md`。

### 7.4 代码中调用（示例：同花快讯）

在 Python 中可直接使用 `db` 模块：

```python
from db import init_db, list_by_date, list_premarket, search, get_latest

# init_db()  # 首次建表
items = list_by_date("2026-03-11")
pre = list_premarket("2026-03-11")
rows = search("原油", limit=10)
latest = get_latest(limit=20)
```

### 7.5 优品题材（优品新题材挖掘）

抓取得到的优品题材数据（题材 + 个股）会写入 SQLite 中的：

- `yp_topic_daily`：按日题材列表（plate_code / plate_name / drive_logic / cons_total 等）。
- `yp_topic_stocks`：题材成分股列表（stock_code / name / reason / rank 等）。

命令行查询工具 `query_yp_topic.py`：

```bash
cd /Users/ben/fin-data

# 已有数据日期
python3 query_yp_topic.py dates

# 某日全部题材（附带前几只成分股）
python3 query_yp_topic.py list 2026-03-11

# 按关键词搜索题材（题材名 / 驱动逻辑 / 个股名）
python3 query_yp_topic.py search 电池 --limit 20 --max-stocks 5

# 查看单个题材详情（全部成分股）
python3 query_yp_topic.py detail 1
```

### 7.6 测试

```bash
pip install pytest
python3 -m pytest tests/ -v
```

## 8. 可视化页面与可扩展架构

### 8.1 快讯检索 / 盘前快讯页面

启动服务后访问 **根路径 /** 即可打开可视化页面，供业务同学校验数据与日常使用：

```bash
python3 -m uvicorn query_api:app --reload --host 0.0.0.0 --port 8000
# 浏览器打开 http://localhost:8000/
```

- **快讯检索**：输入关键词、条数，搜索标题/摘要，结果展示时间、标题、摘要、标签与「查看原文」链接。
- **盘前快讯**：选择日期，查询当日 9:30 前的盘前快讯列表。
- **数据分类**：页头分类 Tab 切换（如「同花快讯」），后续扩展新品类后会自动多一个 Tab。
- **定时任务**：Tab「定时任务」中可管理各分类的抓取任务：新增/编辑/删除、设置 Cron 频率、启用/停用、手动执行、查看执行日志。调度由进程内 APScheduler 完成，服务启动时自动加载已启用任务。

### 8.2 可扩展架构说明

为后续接入更多品类（如东财、财联社等），从三层做了可扩展设计：

| 层级 | 说明 | 扩展方式 |
|------|------|----------|
| **数据源注册** | `sources.py` 中维护 SOURCES 表，每个源提供 id、name、description、handlers | 新增品类：实现该源的查询函数，在 SOURCES 中注册一条 |
| **统一 API** | `/api/v1/sources` 与 `/api/v1/sources/{source_id}/search|premarket|list|dates` | 路由与参数已统一，新源注册后无需改 api_routes.py |
| **前端** | `static/` 下单页：数据源下拉、快讯检索 / 盘前快讯 Tab、结果列表 | 新源自动出现在「数据源」下拉；若某源需单独展示形态，可后续加 Tab 或视图 |

新增数据源步骤（见 `sources.py` 文档字符串）：

1. 实现该数据源的存储与查询（如新表 + 新 db 模块或复用现有）。
2. 在 `sources.py` 的 SOURCES 中注册：`"new_source_id": { "id", "name", "description", "handlers": ... }`。
3. handlers 至少提供：`list_dates`、`list_premarket`、`search`、`list_by_date` 或 `list_by_date_or_range` 等（与现有同花快讯接口一致即可）。

详细说明见 `docs/WEBUI.md`。
