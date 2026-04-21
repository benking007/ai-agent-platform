# fin-data 架构说明

## 1. 系统定位

fin-data 是 OpenClaw 生态中的 **A 股金融数据聚合与智能分析服务**，负责从多个外部数据源采集、存储、查询金融数据，提供五因子市场情绪分析与操作建议，并通过 REST API 向 OpenClaw Agent 技能和 Web UI 提供统一的数据访问。

**技术栈**：Python 3.11+ / FastAPI / SQLite / APScheduler / SnowNLP / jieba / AKShare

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
│  ├── api_routes.py          通用数据源路由                 │
│  ├── strategy_routes.py     策略路由                      │
│  ├── sentiment_routes.py    情绪分析路由 🆕               │
│  ├── industry_leaders/routes.py 行业龙头池路由 🆕          │
│  ├── paper_trade_routes.py  模拟交易路由                   │
│  ├── cron_routes.py         定时任务管理路由                │
│  └── /static                Web UI                       │
├─────────────────────────────────────────────────────────┤
│                   查询/注册层 (Sources)                    │
│  sources.py  ← 数据源注册表 + handler 工厂                │
│  strategies/ ← 策略组合（跨数据源聚合）                     │
├─────────────────────────────────────────────────────────┤
│                 情绪分析层 (Sentiment) 🆕                  │
│  sentiment/                                              │
│  ├── analyzer.py      NLP 情感分析（SnowNLP + jieba）      │
│  ├── scraper.py       社区帖子采集                         │
│  ├── multi_factor.py  五因子模型 + 逆向投资建议             │
│  ├── report_generator.py  HTML 可视化报告                  │
│  └── templates/report.html                               │
│  crawl_sentiment.py  ← 定时爬虫（纳入 cron 管理）          │
├─────────────────────────────────────────────────────────┤
│              行业龙头池 (Industry Leaders) 🆕              │
│  industry_leaders/                                      │
│  ├── schema.py      建表(3表) + 迁移                      │
│  ├── store.py       CRUD / normalize / diff_pool         │
│  ├── importer.py    4源加分+衰减+降级+ST检测+共振入池       │
│  ├── backtest.py    策略回测脚本                           │
│  ├── strategy_adapter.py  给现有策略增加龙头标签            │
│  ├── routes.py      /api/v1/industry-leaders             │
│  ├── exporter.py    JSON/CSV 导出                         │
│  ├── cli.py         20+ 子命令                            │
│  └── seeds/         12 个主题种子包（~1536 条龙头）         │
├─────────────────────────────────────────────────────────┤
│                    存储层 (Database)                      │
│  db.py ← SQLite 建表/读写（14 张表）                      │
│  industry_leaders/schema.py ← industry_* 3 张表 🆕       │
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
│  crawl_sentiment.py      情绪分析 🆕                      │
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
| `query_api.py` | FastAPI 应用入口，组装所有 router，启动/关闭生命周期 | ~490 |
| `db.py` | SQLite 建表（SCHEMA_SQL）、连接管理、所有表的 CRUD 函数 | ~2000 |
| `sources.py` | 数据源注册表（SOURCES dict）、handler 工厂、lazy 加载 | ~450 |
| `api_routes.py` | 通用数据源 API 路由（`/api/v1/sources/{id}/...`） | ~120 |
| `sentiment_routes.py` | 情绪分析 API 路由（`/api/v1/sentiment/...`） | ~170 |
| `cron_store.py` | 定时任务持久化、SOURCE_COMMANDS 映射、任务执行 | ~300 |
| `scheduler.py` | APScheduler 包装、从 DB 加载 cron 表达式 | ~65 |
| `strategies/strategies.py` | 6 个策略算法（含 industry_leader_consensus 🆕） | ~440 |
| `industry_leaders/` 🆕 | 行业龙头池子项目（schema/store/importer/routes/cli/seeds） | ~3500 |
| `crawl_sentiment.py` | 情绪分析定时爬虫（五因子分析 → 写入 DB） | ~250 |
| `sentiment/analyzer.py` | SnowNLP + jieba + 金融词典情感分析 | ~490 |
| `sentiment/multi_factor.py` | 五因子模型 + 逆向投资操作建议生成 | ~550 |
| `sentiment/scraper.py` | 社区帖子采集（含模拟数据降级） | ~560 |
| `sentiment/report_generator.py` | Jinja2 HTML 可视化报告生成 | ~110 |
| `paper_trade.py` | 模拟交易引擎（开仓、平仓、快照、信号记录） | ~1000 |
| `jin10_handler.py` | 金十数据 MCP 客户端封装 | ~340 |
| `crawl_*.py` (x6) | 各数据源爬虫脚本 | 各 100-250 |
| `realtime_*.py` (x3) | 实时数据（不存储） | 各 100-300 |
| `sync_to_db.py` | JSON 文件 → SQLite 同步工具 | ~100 |

---

## 4. 数据流

### 4.1 存储型数据源（7 个）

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

### 4.5 行业龙头池 🆕

```
手工种子 (seed pack)                 多数据源自动归集 (importer)
        │                                    │
        ▼                                    ▼
  industry_leaders/store.py  ←──────────  industry_leaders/importer.py
    │  CRUD / normalize / history              │
    │                                          ├── yp_topic (题材=行业)
    ├── industry_categories   (290 行业)       ├── org_trade (评分校准)
    ├── industry_leaders      (1536 龙头)       ├── kline_stats (评分校准)
    └── industry_leader_history (审计)          └── xuangubao (评分校准)
        │                                    │
        ▼                                    ├── daily_decay()      每日score衰减
  routes.py                                  ├── auto_demote_and_retire()  降级/退池
    │                                        ├── check_st_delist()  ST检测退池
    ├── /api/v1/industry-leaders/...          ├── _try_auto_admit()  多源共振入池
    ├── /backtest/consensus                  └── suggest_promote_auto_pool()  升格建议
    └── /auto-pool/suggest
        │
        ▼
  strategy_adapter.py → enrich_with_leader_tag() → 给 strategies/ 增维
  strategies.py → run_industry_leader_consensus() → 综合评分策略
  static/ → 前端 tab "行业龙头"
```

### 4.4 情绪分析层 🆕

```
社区帖子 + 同花顺快讯 + AKShare(北向/涨跌停/K线) + 策略数据(机构/情绪强度)
    │
    ▼
crawl_sentiment.py  ──── 定时执行（交易时段每 15 分钟）
    │
    ├── sentiment/scraper.py       采集社区帖子
    ├── sentiment/analyzer.py      NLP 情感分析
    ├── sentiment/multi_factor.py  五因子模型评分
    │       │
    │       ├── 因子1: 社区情绪 (25%)  ← SnowNLP + 金融词典
    │       ├── 因子2: 资金面 (20%)    ← AKShare 北向资金 + DB 机构龙虎榜
    │       ├── 因子3: 市场面 (25%)    ← 涨跌停 + 涨跌家数 + 成交额 + 指数
    │       ├── 因子4: 技术面 (15%)    ← 均线偏离 + 动能 + 波动率
    │       └── 因子5: 情绪强度 (15%)  ← 涨停池规模 + 连板 + 题材集中度
    │
    ├── → 综合评分 → 逆向投资操作建议（恐慌买入/乐观减仓）
    ├── → HTML 可视化报告
    └── → 写入 SQLite sentiment_cache 表
               │
               ▼
    sentiment_routes.py  →  /api/v1/sentiment/analysis|advice|factors|...
               │
               ▼
    Agent 调用 / Web UI
```

**逆向投资逻辑：**

| 综合分数 | 情绪等级 | 操作建议 | 投资逻辑 |
|---------|---------|---------|---------|
| 0.85+ | 极度乐观 | 🔴 减仓止盈 | "别人贪婪时恐惧" |
| 0.70-0.85 | 乐观 | 🟠 逐步减仓 | 市场过热，锁定利润 |
| 0.55-0.70 | 偏多 | 🟡 持股待涨 | 顺势持有 |
| 0.45-0.55 | 中性 | ⚖️ 持仓观望 | 方向不明 |
| 0.30-0.45 | 偏空 | 🟢 轻仓试探 | 小仓位试探 |
| 0.15-0.30 | 恐慌 | 🟢 分批买入 | "别人恐惧时贪婪" |
| 0-0.15 | 极度恐慌 | ⭐ 重仓买入 | 历史底部区域 |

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
    "sentiment_analysis": {     # 🆕 情绪分析
        "id": "sentiment_analysis",
        "name": "市场情绪分析",
        "description": "基于五因子模型的市场情绪分析，含操作建议",
        "handlers": None,
    },
    ...
}
```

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

---

## 6. 数据库 Schema

SQLite 数据库 `data/fin_data.db`，包含 **17 张表**：

**数据源表（7 张）**：
| 表 | 数据源 | 主键策略 |
|---|--------|---------|
| `ths_flash` | 同花快讯 | id（来自上游） |
| `yp_topic_daily` + `yp_topic_stocks` | 优品题材 | 自增 + UNIQUE |
| `xuangubao_pool` | 选股通全 | 自增 + INDEX(date, pool_name) |
| `eastmoney_org_trade` | 东财机构买卖 | 自增 + INDEX(date, secucode) |
| `emo_mover_interpret` | 情绪异动 | 自增 + INDEX(date, symbol) |
| `sentiment_popular` | 人气股 | 自增 + UNIQUE(date, symbol_code) |
| `sentiment_cache` 🆕 | 情绪分析缓存 | 自增 + UNIQUE(date, time) |

**模拟交易表（6 张）**：
| 表 | 用途 |
|---|------|
| `market_calendar` | A 股交易日历 |
| `paper_strategy_runs` | 策略运行批次 |
| `paper_positions` | 持仓主表 |
| `paper_trades` | 成交流水 |
| `paper_position_snapshots` | 持仓快照 |
| `paper_position_signals` | 信号命中记录 |

**行业龙头池表（3 张）🆕**：
| 表 | 用途 |
|---|------|
| `industry_categories` | 行业分类（一/二/三级，code 唯一） |
| `industry_leaders` | 龙头池（tier/tag/source/score/listing/start_date/end_date） |
| `industry_leader_history` | 入退池/升降级/衰减/pending 变更轨迹 |

**定时任务表**：
| 表 | 用途 |
|---|------|
| `cron_tasks` | 任务定义 |
| `cron_logs` | 执行日志 |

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

**已注册的爬虫命令：**

| source_id | 命令 | 说明 |
|-----------|------|------|
| `ths_flash` | `crawl_ths_flash.py` | 同花顺快讯 |
| `yp_topic` | `crawl_yp_topic.py` | 优品题材 |
| `xuangubao_pool` | `crawl_xuangubao_pool.py` | 选股通全 |
| `eastmoney_org_trade` | `crawl_eastmoney_org_trade.py` | 东财机构买卖 |
| `emo_mover_interpret` | `crawl_emo_mover_interpret.py` | 情绪异动 |
| `sentiment_popular` | `crawl_sentiment_popular.py` | 人气股 |
| `sentiment_analysis` 🆕 | `crawl_sentiment.py` | 五因子情绪分析 |
| `industry_leaders_daily` 🆕 | `importer.import_all(today)` 内嵌 | 龙头池每日归集（衰减→加分→ST→降级） |
| `industry_leaders_weekly` 🆕 | pool-review 内嵌 | 龙头池周维护建议（dry-run） |

建议 cron 表达式：
- 情绪分析：`*/15 9-15 * * 1-5`（交易时段每 15 分钟）
- 龙头日归集：`30 16 * * 1-5`（每日盘后）
- 龙头周维护：`0 9 * * 1`（周一上午）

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
```

---

## 9. API 端点一览

**数据源（通用路由）**：
```
GET /api/v1/sources                          列出所有数据源（含 sentiment_analysis）
GET /api/v1/sources/{id}/dates               可用日期
GET /api/v1/sources/{id}/list?date=           按日期查询
GET /api/v1/sources/{id}/search?q=&limit=    关键词搜索
GET /api/v1/sources/{id}/latest?limit=       最新 N 条
```

**情绪分析 🆕**：
```
GET  /api/v1/sentiment/analysis              完整五因子分析（核心接口）
GET  /api/v1/sentiment/advice                仅返回操作建议（轻量）
GET  /api/v1/sentiment/factors               五因子评分明细
GET  /api/v1/sentiment/market                市场行情快照
GET  /api/v1/sentiment/report/latest         最新报告信息
GET  /api/v1/sentiment/report/download/{fn}  下载 HTML 报告
POST /api/v1/sentiment/refresh               手动触发分析刷新
```

**实时数据**：
```
GET /api/v1/realtime/quotes
GET /api/v1/realtime/conditions
GET /api/v1/realtime/precious-metals
```

**策略**：
```
GET /api/v1/strategies
GET /api/v1/strategies/{id}?date=&top=
GET /api/v1/strategies/industry_leader_consensus?date=&industry=&listing=&limit=  🆕
```

**行业龙头池 🆕**：
```
GET    /api/v1/industry-leaders/categories
POST   /api/v1/industry-leaders/categories
GET    /api/v1/industry-leaders/categories/{code}?recursive=1&listing=
GET    /api/v1/industry-leaders/leaders?industry=&tier=&tag=&listing=&active=&limit=
POST   /api/v1/industry-leaders/leaders
PATCH  /api/v1/industry-leaders/leaders/{id}
DELETE /api/v1/industry-leaders/leaders/{id}
GET    /api/v1/industry-leaders/leaders/{id}/history
GET    /api/v1/industry-leaders/leaders/diff?from=&to=&industry=&listing=
GET    /api/v1/industry-leaders/by-stock/{code}?listing=&active=
POST   /api/v1/industry-leaders/import?source=all&date=
GET    /api/v1/industry-leaders/export?fmt=json|csv
GET    /api/v1/industry-leaders/backtest/consensus?start=&end=&industry=&top=&watch=
GET    /api/v1/industry-leaders/auto-pool/suggest?min_score=&min_events=
```

**模拟交易**：
```
GET  /api/v1/paper-trade/overview
GET  /api/v1/paper-trade/positions
POST /api/v1/paper-trade/positions/refresh
GET  /api/v1/paper-trade/trades
```

**定时任务**：
```
GET/POST     /api/v1/cron/tasks
PATCH/DELETE /api/v1/cron/tasks/{id}
POST         /api/v1/cron/tasks/{id}/run
GET          /api/v1/cron/logs
```

---

## 10. 当前架构优势

1. **handler 注册模式**：新数据源无需改路由代码，实现 handler dict 即可接入
2. **lazy 加载**：handler 首次访问时才实例化，避免循环导入和启动开销
3. **router 组合**：FastAPI 多 router 组装，各功能域独立
4. **存储/实时分离**：需要存储的走 SQLite，实时数据直接透传
5. **爬虫独立**：每个 `crawl_*.py` 是独立脚本，可单独调试和运行
6. **策略可组合**：策略层从多数据源取数据交叉分析，与数据源解耦
7. **情绪分析内嵌** 🆕：五因子模型直接调用 DB 和策略函数，不走 HTTP，零开销
8. **缓存模式** 🆕：情绪分析结果缓存在 SQLite，API 读缓存 <10ms 响应
9. **行业龙头池** 🆕：手工 + 4 源自动归集 + 衰减/降级/退池闭环 + 多源共振自动入池 + ST 自动检测 + 回测脚本 + 前端面板

---

## 11. 目录结构

```
fin-data/
├── query_api.py                 # FastAPI 入口
├── db.py                        # 数据库层（schema + CRUD，14 张表）
├── sources.py                   # 数据源注册表（11 个数据源，含 industry_leaders 🆕）
├── api_routes.py                # 通用数据源路由
├── sentiment_routes.py          # 🆕 情绪分析路由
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
├── crawl_sentiment.py           # 🆕 爬虫：情绪分析
├── sentiment/                   # 🆕 情绪分析子包
│   ├── __init__.py
│   ├── config.py                # 子包配置
│   ├── analyzer.py              # NLP 情感分析
│   ├── scraper.py               # 社区帖子采集
│   ├── multi_factor.py          # 五因子模型
│   ├── report_generator.py      # HTML 报告生成
│   └── templates/
│       └── report.html          # 报告模板
├── realtime_quotes.py           # 实时：腾讯行情
├── realtime_conditions.py       # 实时：海通条件选股
├── realtime_precious_metals.py  # 实时：贵金属
├── jin10_handler.py             # 实时：金十 MCP
├── tushare_handler.py           # Tushare 金融数据
├── strategies/                  # 策略算法（6 个，含 industry_leader_consensus 🆕）
│   └── strategies.py
├── industry_leaders/            # 🆕 行业龙头池子项目
│   ├── schema.py store.py importer.py exporter.py routes.py cli.py
│   ├── strategy_adapter.py backtest.py
│   └── seeds/ (12 个主题种子包)
├── requirements.txt             # Python 依赖
├── deploy.sh                    # 部署管理脚本
├── data/                        # 数据文件（运行时生成）
│   └── fin_data.db
├── static/                      # Web UI
├── tests/                       # 测试
├── scripts/                     # 辅助脚本
└── docs/                        # 文档
```
