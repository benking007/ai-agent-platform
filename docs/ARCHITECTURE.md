# fin-data 架构说明

## 1. 系统定位

fin-data 是 OpenClaw 生态中的 **A 股金融数据聚合服务**，负责从多个外部数据源采集、存储、查询金融数据，并通过 REST API 向 OpenClaw Agent 技能和 Web UI 提供统一的数据访问。

**技术栈**：Python 3.11+ / FastAPI / SQLite / APScheduler / requests

---

## 2. 分层架构

```
┌─────────────────────────────────────────────────────────┐
│                    技能层 (Skills)                        │
│  fin-data-flash / fin-data-topic / fin-data-index / ... │
│  （OpenClaw Agent 通过 HTTP 调用 API 层）                 │
├─────────────────────────────────────────────────────────┤
│                    API 层 (FastAPI)                       │
│  query_api.py ← app 入口                                 │
│  ├── api_routes.py        通用数据源路由                   │
│  ├── strategy_routes.py   策略路由                        │
│  ├── paper_trade_routes.py 模拟交易路由                    │
│  ├── cron_routes.py       定时任务管理路由                  │
│  └── /static              Web UI                         │
├─────────────────────────────────────────────────────────┤
│                   查询/注册层 (Sources)                    │
│  sources.py  ← 数据源注册表 + handler 工厂                │
│  strategies/ ← 策略组合（跨数据源聚合）                     │
├─────────────────────────────────────────────────────────┤
│                    存储层 (Database)                      │
│  db.py ← SQLite 建表/读写（13 张表）                      │
│  data/fin_data.db ← 数据库文件                            │
│  data/{source}/*.json ← 爬虫原始 JSON 归档               │
├─────────────────────────────────────────────────────────┤
│                   采集层 (Crawlers)                       │
│  crawl_ths_flash.py      同花快讯                         │
│  crawl_yp_topic.py       优品题材                         │
│  crawl_xuangubao_pool.py 选股通全                         │
│  crawl_eastmoney_org_trade.py 东财机构买卖                │
│  crawl_emo_mover_interpret.py 情绪异动                    │
│  crawl_sentiment_popular.py   人气股                      │
├─────────────────────────────────────────────────────────┤
│                  实时数据层 (Realtime)                     │
│  realtime_quotes.py          腾讯实时行情                  │
│  realtime_conditions.py      海通条件选股                  │
│  realtime_precious_metals.py 贵金属价格                    │
│  jin10_handler.py            金十数据 (MCP)               │
│  （不经过 SQLite，直接从外部 API 获取并返回）               │
└─────────────────────────────────────────────────────────┘
```

---

## 3. 核心模块职责

| 文件 | 职责 | 行数 |
|------|------|------|
| `query_api.py` | FastAPI 应用入口，组装所有 router，启动/关闭生命周期 | ~480 |
| `db.py` | SQLite 建表（SCHEMA_SQL）、连接管理、所有表的 CRUD 函数 | ~1780 |
| `sources.py` | 数据源注册表（SOURCES dict）、handler 工厂、lazy 加载 | ~390 |
| `api_routes.py` | 通用数据源 API 路由（`/api/v1/sources/{id}/...`） | ~120 |
| `cron_store.py` | 定时任务持久化、SOURCE_COMMANDS 映射、任务执行 | ~300 |
| `scheduler.py` | APScheduler 包装、从 DB 加载 cron 表达式 | ~65 |
| `strategies/strategies.py` | 5 个策略算法（机构共识、人气资金共振等） | ~280 |
| `paper_trade.py` | 模拟交易引擎（开仓、平仓、快照、信号记录） | ~1000 |
| `jin10_handler.py` | 金十数据 MCP 客户端封装 | ~340 |
| `crawl_*.py` (x6) | 各数据源爬虫脚本 | 各 100-250 |
| `realtime_*.py` (x3) | 实时数据（不存储） | 各 100-300 |
| `sync_to_db.py` | JSON 文件 → SQLite 同步工具 | ~100 |

---

## 4. 数据流

### 4.1 存储型数据源（6 个）

```
外部网站 API
    │
    ▼
crawl_*.py  ──── 定时爬取（APScheduler cron）
    │
    ├── 写入 data/{source}/YYYY-MM-DD.json（原始归档）
    │
    └── 写入 SQLite db.upsert_*()
           │
           ▼
    db.list_by_date() / db.search() / ...
           │
           ▼
    sources.py handler dict
           │
           ▼
    api_routes.py  →  /api/v1/sources/{id}/list|search|dates|...
           │
           ▼
    OpenClaw 技能 / Web UI
```

### 4.2 实时数据源（4 个）

```
外部 API（腾讯行情 / 海通选股 / 贵金属 / 金十MCP）
    │
    ▼
realtime_*.py / jin10_handler.py
    │  （不写数据库，直接返回）
    ▼
query_api.py 路由  →  /api/v1/realtime/quotes|conditions|precious-metals
    │                  /api/v1/sources/jin10/...
    ▼
OpenClaw 技能 / Web UI
```

### 4.3 策略层

```
多数据源查询结果
    │
    ▼
strategies.py  ── 组合/排序/交叉/过滤
    │
    ▼
strategy_routes.py  →  /api/v1/strategies/{strategy_id}
```

---

## 5. 数据源注册机制

**核心设计**：`sources.py` 中的 `SOURCES` 字典 + handler 工厂函数。

```python
# sources.py 注册模式
SOURCES = {
    "ths_flash": {
        "id": "ths_flash",
        "name": "同花快讯",
        "description": "...",
        "handlers": None,       # lazy — 首次访问时填充
    },
    ...
}

# handler 工厂（每个数据源一个）
def _ths_flash_handlers() -> dict:
    from db import list_by_date, search, ...
    return {
        "list_dates":   list_dates,
        "list_by_date": list_by_date,
        "search":       search,
        ...
    }

# lazy 加载
def get_source_handlers(source_id) -> dict:
    src = SOURCES[source_id]
    if src["handlers"] is None:
        src["handlers"] = _get_handlers(source_id)  # 调用工厂
    return src["handlers"]
```

**优势**：
- 添加新数据源无需修改 API 路由代码
- handler 延迟加载避免循环导入
- 统一接口让前端和技能可以通用调用

**handler 标准接口**（每个数据源应实现）：

| 方法 | 签名 | 必需 |
|------|------|------|
| `list_dates` | `() -> list[str]` | 是 |
| `list_by_date` | `(date: str) -> list[dict]` | 是 |
| `list_by_date_range` | `(start: str, end: str) -> list[dict]` | 是 |
| `search` | `(keyword: str, limit: int) -> list[dict]` | 是 |
| `get_latest` | `(limit: int) -> list[dict]` | 是 |
| `count_by_date` | `(date: str) -> int` | 是 |
| `get_by_id` | `(id: int) -> dict \| None` | 否 |
| `list_premarket` | `(date: str) -> list[dict]` | 否 |
| `list_by_date_or_range` | `(date, start, end) -> list[dict]` | 否（有通用 fallback） |

---

## 6. 数据库 Schema

SQLite 数据库 `data/fin_data.db`，包含 13 张表：

**数据源表（6 张）**：
| 表 | 数据源 | 主键策略 |
|---|--------|---------|
| `ths_flash` | 同花快讯 | id（来自上游） |
| `yp_topic_daily` + `yp_topic_stocks` | 优品题材 | 自增 + UNIQUE(source_id, date, plate_code) |
| `xuangubao_pool` | 选股通全 | 自增 + INDEX(date, pool_name) |
| `eastmoney_org_trade` | 东财机构买卖 | 自增 + INDEX(date, secucode) |
| `emo_mover_interpret` | 情绪异动 | 自增 + INDEX(date, symbol) |
| `sentiment_popular` | 人气股 | 自增 + UNIQUE(date, symbol_code) |

**模拟交易表（6 张）**：
| 表 | 用途 |
|---|------|
| `market_calendar` | A 股交易日历 |
| `paper_strategy_runs` | 策略运行批次 |
| `paper_positions` | 持仓主表 |
| `paper_trades` | 成交流水 |
| `paper_position_snapshots` | 持仓快照 |
| `paper_position_signals` | 信号命中记录 |

**定时任务表（由 cron_store.py 管理，init_cron_tables() 创建）**：
| 表 | 用途 |
|---|------|
| `cron_tasks` | 任务定义 |
| `cron_logs` | 执行日志 |

所有表在 `db.init_db()` 中通过 `CREATE TABLE IF NOT EXISTS` 创建，支持幂等初始化。

---

## 7. 定时任务机制

```
cron_store.py SOURCE_COMMANDS   →   定义每个数据源的爬虫命令
        │
        ▼
scheduler.py APScheduler       →   按 cron 表达式定时触发
        │
        ▼
cron_store.py run_task_impl()  →   subprocess 执行爬虫脚本
        │
        ▼
crawl_*.py                     →   爬取数据 → 写入 JSON + SQLite
```

任务可通过 API 管理：
- `GET/POST /api/v1/cron/tasks` — 列表/创建
- `PATCH/DELETE /api/v1/cron/tasks/{id}` — 修改/删除
- `POST /api/v1/cron/tasks/{id}/run` — 立即执行

---

## 8. 模拟交易子系统

```
paper_trade_scheduler.py          定时任务入口
        │
        ├── weekly_buy_job()      每周选股开仓
        ├── daily_sell_job()       每日检查平仓
        └── weekly_snapshot_job()  每周持仓快照
              │
              ▼
paper_trade.py                    交易引擎
        │
        ├── execute_strategy_run()  调用选股策略 → 生成信号 → 建仓
        ├── close_due_positions()   到期平仓 → 计算收益
        └── refresh_open_positions() 更新持仓实时数据
              │
              ▼
paper_trade_routes.py             API 查询
        │
        ├── /api/v1/paper-trade/overview     总览指标
        ├── /api/v1/paper-trade/positions    持仓列表
        ├── /api/v1/paper-trade/trades       成交流水
        └── /api/v1/paper-trade/runs         策略运行历史
```

---

## 9. API 端点一览

**数据源（通用路由）**：
```
GET /api/v1/sources                          列出所有数据源
GET /api/v1/sources/{id}/dates               可用日期
GET /api/v1/sources/{id}/list?date=&start=&end=  按日期查询
GET /api/v1/sources/{id}/search?q=&limit=    关键词搜索
GET /api/v1/sources/{id}/latest?limit=       最新 N 条
GET /api/v1/sources/{id}/item?id=            按 ID 获取
GET /api/v1/sources/{id}/premarket?date=     盘前数据
```

**实时数据**：
```
GET /api/v1/realtime/quotes?symbols=sh000001,sz399001
GET /api/v1/realtime/conditions?strategy=box_breakout  或  ?q=自然语言
GET /api/v1/realtime/precious-metals?products=hf_XAU,hf_XAG
```

**策略**：
```
GET /api/v1/strategies                       策略列表
GET /api/v1/strategies/{id}?date=&top=       执行策略
```

**模拟交易**：
```
GET  /api/v1/paper-trade/overview
GET  /api/v1/paper-trade/positions
POST /api/v1/paper-trade/positions/refresh
GET  /api/v1/paper-trade/trades
GET  /api/v1/paper-trade/runs
POST /api/v1/paper-trade/runs/execute
```

**定时任务**：
```
GET/POST     /api/v1/cron/tasks
PATCH/DELETE /api/v1/cron/tasks/{id}
POST         /api/v1/cron/tasks/{id}/run
GET          /api/v1/cron/tasks/{id}/logs
GET          /api/v1/cron/logs
```

**兼容路由**（旧接口）：
```
GET /flash?date=             GET /flash/premarket?date=
GET /flash/search?q=         GET /flash/latest?limit=
GET /flash/{id}              GET /flash/meta/dates
```

---

## 10. 当前架构优势

1. **handler 注册模式**：新数据源无需改路由代码，实现 handler dict 即可接入
2. **lazy 加载**：handler 首次访问时才实例化，避免循环导入和启动开销
3. **router 组合**：FastAPI 多 router 组装，各功能域独立
4. **存储/实时分离**：需要存储的走 SQLite，实时数据直接透传，各取所长
5. **爬虫独立**：每个 `crawl_*.py` 是独立脚本，可单独调试和运行
6. **策略可组合**：策略层从多数据源取数据交叉分析，与数据源解耦

---

## 11. 已知局限与改进方向

### 局限 1：handler 接口隐式

当前 handler 是 `dict[str, callable]`，没有明确约定哪些方法必须实现、哪些可选。新数据源开发者需要参照现有实现猜测。

**改进方向**：定义 `SourceHandlerProtocol`（Python Protocol 类），让类型检查器和开发者都能明确知道契约。

### 局限 2：db.py 单体

所有 13 张表的 schema + 全部 CRUD 函数在一个 1780 行文件中。添加新数据源需要在这个大文件中追加代码。

**改进方向**：拆分为 `db/` 子包，每个数据源一个子模块（`db/ths_flash.py`、`db/xuangubao_pool.py`...），`db/__init__.py` 统一导出。

### 局限 3：数据源特殊参数硬编码在路由中

`api_routes.py` 中有 `if source_id == "xuangubao_pool"` 这类逻辑，新数据源如果有自定义查询参数就需要改路由代码。

**改进方向**：在 SOURCES 注册表中声明 `custom_params`，路由层读取元数据动态处理。

### 局限 4：策略直接引用 db 函数

`strategies.py` 直接 `from db import list_xxx_by_date`，与存储层紧耦合。

**改进方向**：策略通过 `sources.get_source_handlers()` 获取数据，而非直接调用 db 函数。

### 局限 5：定时任务命令硬编码

`cron_store.py` 的 `SOURCE_COMMANDS` 字典中写死了每个数据源的爬虫命令。

**改进方向**：将刷新策略（爬虫命令、cron 表达式、是否实时）纳入 SOURCES 注册表元数据。

### 演进路线图

| 阶段 | 内容 | 风险 |
|------|------|------|
| **Phase 1** | 定义 SourceHandlerProtocol；api_routes 中提取 SourceDispatcher | 低 — 不改现有逻辑，只加抽象层 |
| **Phase 2** | db.py 拆分为子包；策略层改用 handler 获取数据 | 中 — 需要调整 import 路径 |
| **Phase 3** | SOURCES 元数据扩展（custom_params, refresh_strategy）；统一实时/存储数据源注册 | 中 — 涉及多文件改动 |

---

## 12. 目录结构

```
extensions/fin-data/
├── query_api.py                 # FastAPI 入口
├── db.py                        # 数据库层（schema + CRUD）
├── sources.py                   # 数据源注册表
├── api_routes.py                # 通用数据源路由
├── strategy_routes.py           # 策略路由
├── paper_trade_routes.py        # 模拟交易路由
├── cron_routes.py               # 定时任务路由
├── cron_store.py                # 任务持久化与执行
├── scheduler.py                 # APScheduler 包装
├── paper_trade.py               # 模拟交易引擎
├── paper_trade_scheduler.py     # 模拟交易定时任务
├── sync_to_db.py                # JSON → SQLite 同步
├── crawl_ths_flash.py           # 爬虫：同花快讯
├── crawl_yp_topic.py            # 爬虫：优品题材
├── crawl_xuangubao_pool.py      # 爬虫：选股通全
├── crawl_eastmoney_org_trade.py # 爬虫：东财机构买卖
├── crawl_emo_mover_interpret.py # 爬虫：情绪异动
├── crawl_sentiment_popular.py   # 爬虫：人气股
├── realtime_quotes.py           # 实时：腾讯行情
├── realtime_conditions.py       # 实时：海通条件选股
├── realtime_precious_metals.py  # 实时：贵金属
├── jin10_handler.py             # 实时：金十MCP客户端
├── condition_keywords.json      # 条件选股关键词映射（42 策略）
├── requirements.txt             # Python 依赖
├── deploy.sh                    # 部署管理脚本
├── .gitignore
├── data/                        # 数据文件（运行时生成）
│   ├── fin_data.db              # SQLite 数据库
│   ├── ths_flash/               # JSON 归档
│   ├── emo_mover_interpret/
│   ├── eastmoney_org_trade/
│   └── xuangubao_pool/
├── logs/                        # 运行日志
├── static/                      # Web UI
├── strategies/                  # 策略算法
│   └── strategies.py
├── tests/                       # 测试
├── scripts/                     # 辅助脚本
└── docs/                        # 文档（本文件所在）
```
