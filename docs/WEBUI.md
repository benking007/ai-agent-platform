# 可视化页面与可扩展架构

本文档说明 Web 查询后台的使用方式，以及在多数据源（快讯 / 题材 / 池子 / 机构买卖 / 情绪异动解读 / 人气股）场景下的前后端分层与扩展方式。

## 启动与访问

```bash
# 安装依赖（若未安装，建议使用虚拟环境）
pip install fastapi uvicorn apscheduler pytest

# 启动服务（项目根目录）
python3 -m uvicorn query_api:app --reload --host 0.0.0.0 --port 8000
```

浏览器访问：`http://localhost:8000/`

- **分类切换**（页面上方的「同花快讯 / 优品题材 / 选股通全 / 机构买卖（东财） / 情绪异动解读」）：
  - 决定当前使用的数据源与检索逻辑。
- **功能 Tab**：
  - **快讯检索**：基于 `/api/v1/sources/{source_id}/search` 的历史/结构化检索。
  - **盘前快讯**：仅同花快讯可用，查询当日 9:30 前快讯。
  - **实时行情**：基于 `/api/v1/realtime/quotes` 查询大盘指数 / 个股最新报价。
  - **条件选股**：基于 `/api/v1/realtime/conditions` 按预设策略或自定义条件做实时选股。
  - **人气股**：基于 `/api/v1/sources/sentiment_popular/list` 查询历史「人气股 TopN」数据。
  - **定时任务**：管理各数据源的抓取任务。
  - **行业龙头** 🆕：行业龙头池全功能面板（行业树 + 龙头表 + 反查 + diff + 自动池建议）。

## 架构概览
  - 仅在分类为「同花快讯」时可用，选择日期 → 查询当日 9:30 前快讯列表。
  - 其他分类（优品题材 / 选股通全 / 机构买卖 / 情绪异动解读）不适用，该 Tab 会自动禁用。
- **定时任务 Tab**：
  - 管理所有数据源的抓取任务——新增/编辑/删除任务、设置 Cron 频率、启用/停用、手动执行、查看执行日志。

- **行业龙头 Tab** 🆕（`static/industry_leaders_snippet.{js,css}`）：
  - **顶部工具栏**：行业代码输入 / 市场选择（全部/A 股/港股）/ tier 筛选 / 递归子行业开关 / 查询按钮
  - **左侧行业树**：按 `parent_code` 递归渲染 290 个行业节点，**点击节点自动填充查询条件并加载龙头**
  - **在池龙头表**：显示行业码/名/股票/市场/tier（颜色区分 1=红/2=橙/3=灰）/score/source，每行有"反查"按钮
  - **反查 by-stock**：输入股票代码，列出该票全部跨行业身份
  - **区间 diff**：选择 from/to 日期，彩色 chips 展示 added/removed/promoted/demoted/silent 汇总 + 明细列表
  - **IND_EXT_AUTO 升格建议**：查询自动池中累计共振多次的标的及其题材归类线索
  - 前端文件独立于 `app.js`，通过 `index.html` 底部 `<script>` 块监听 tab 切换事件触发初始化

## 架构概览

```
┌─────────────────────────────────────────────────────────────────┐
│  前端 static/ (index.html, app.js, style.css)                     │
│  分类 Tab: 同花快讯 / 优品题材 / 选股通全 / 机构买卖 / 异动解读 / 人气股 │
│  功能 Tab: 快讯检索 / 盘前快讯 / 实时行情 / 条件选股 / 人气股 / 定时任务 │
│  搜索/按日按钮 → 调用 /api/v1/sources/{source_id}/...            │
│  实时行情 → 调用 /api/v1/realtime/quotes                         │
│  条件选股 → 调用 /api/v1/realtime/conditions                     │
└─────────────────────────────────────────────────────────────────┘
                                   │
                                   ▼
┌─────────────────────────────────────────────────────────────────┐
│  API 层 api_routes.py                                             │
│  GET /api/v1/sources  → 列出数据源                                │
│  GET /api/v1/sources/{id}/search?q=&limit=                       │
│  GET /api/v1/sources/{id}/premarket?date=                        │
│  GET /api/v1/sources/{id}/list?date= 或 ?start=&end=              │
│  GET /api/v1/sources/{id}/dates  等                               │
└─────────────────────────────────────────────────────────────────┘
                                   │
                                   ▼
┌─────────────────────────────────────────────────────────────────┐
│  数据源层 sources.py                                              │
│  SOURCES 注册表：id → { name, description, handlers }             │
│  handlers: list_dates, list_premarket, search, list_by_date...   │
└─────────────────────────────────────────────────────────────────┘
                                   │
                   ┌───────────────┴────────────────────────────┐
                   ▼                                            ▼
         ths_flash / yp_topic / xuangubao_pool           eastmoney_org_trade / emo_mover_interpret / sentiment_popular
         （同花快讯 / 优品题材 / 选股通全）             （机构买卖·东财 / 情绪异动解读 / 人气股）
         存储与查询均通过 db.py                             存储与查询同样在 db.py
```

## 前端交互与各分类查询逻辑

### 1）同花快讯

- **搜索 Tab（快讯检索）**
  - 关键词：标题 / 摘要。
  - 行为：`GET /api/v1/sources/ths_flash/search?q=&limit=`
  - 结果：快讯列表，包含时间、标题、摘要、标签与「查看原文」链接。
- **盘前快讯 Tab**
  - 选择日期 → `GET /api/v1/sources/ths_flash/premarket?date=YYYY-MM-DD`
  - 结果：当日 9:30 之前的盘前快讯列表。

### 2）优品题材

- **搜索 Tab（题材检索）**
  - 关键词：题材名 / 驱动逻辑 / 个股名。
  - 行为：`GET /api/v1/sources/yp_topic/search?q=&limit=`
  - 结果：题材卡片列表（题材名 + 驱动逻辑 + 部分代表个股）。
- **按题材日期查询**
  - 「题材日期」一行仅在分类为「优品题材」时显示。
  - 点击「按日期查询题材」按钮：
    - `GET /api/v1/sources/yp_topic/list?date=YYYY-MM-DD`

### 3）选股通全

- **搜索 Tab（池子检索）**
  - 关键词：股票名 / 代码 / 上榜理由。
  - 行为：`GET /api/v1/sources/xuangubao_pool/search?q=&limit=`
  - 结果：池子行（日期 / 池类型 / 代码 / 名称 / 涨跌幅 / 连板数 / 上榜理由）。
- **按池子日期 + 池类型查询**
  - 「池子日期 + 池类型」一行仅在分类为「选股通全」时显示。
  - 点击「按日查询」按钮：
    - `GET /api/v1/sources/xuangubao_pool/list?date=YYYY-MM-DD&pool_name=limit_up`
  - 若不指定池类型，返回 `{date, pools:{pool_name:[...]}}`。

### 4）机构买卖（东财）

- **搜索 Tab（机构买卖检索）**
  - 关键词：股票名 / 代码 / 上榜原因。
  - 行为：`GET /api/v1/sources/eastmoney_org_trade/search?q=&limit=`
  - 结果：机构买卖行：
    - 头部：日期 / 市场 / 当日排名；
    - 主体：代码 + 名称；
    - 副标题：涨跌幅、净买入、买入/卖出金额；
    - 下方摘要：上榜原因。
- **按交易日期查询**
  - 「交易日期」一行仅在分类为「机构买卖（东财）」时显示。
  - 点击「按日查询机构买卖」按钮：
    - `GET /api/v1/sources/eastmoney_org_trade/list?date=YYYY-MM-DD`

### 5）情绪异动解读

- **搜索 Tab（异动解读检索）**
  - 关键词：股票名 / 代码 / 异动关键词。
  - 行为：`GET /api/v1/sources/emo_mover_interpret/search?q=&limit=`
  - 结果：异动解读卡片：
    - 头部：日期 + 时间（从池子里的 `last_limit_up` 时间戳换算）；
    - 主体：代码 + 名称；
    - 副标题：简单的异动类型（当前为“涨停异动”）；
    - 正文：`surge_reason.stock_reason` + 相关板块 `plate_reason` + 连板信息拼接后的多行文本；
    - 标签：来自 `related_plates[*].plate_name`（如“智能电网”“风电”等）。
- **按异动日期查询**
  - 「异动日期」一行仅在分类为「情绪异动解读」时显示。
  - 点击「按日查询异动解读」按钮：
    - `GET /api/v1/sources/emo_mover_interpret/list?date=YYYY-MM-DD`
  - 结果：该日全部情绪异动解读，按时间升序展示。

### 6）实时行情（指数 / 个股）

- **实时行情 Tab**
  - 输入框「代码列表」：
    - 逗号分隔的 `sh` / `sz` 代码（如 `sh000001,sz399001,sh600570`）；
    - 留空时使用内置默认指数列表（上证指数 / 深成指 / 创业板指 / 上证50 / 沪深300 / 中证500 / 中证全指）。
  - 行为：
    - `GET /api/v1/realtime/quotes`（无参数时）；
    - 或 `GET /api/v1/realtime/quotes?symbols=sh000001,sz399001,sh600570`。
  - 结果：统一的行情卡片列表（指数 / 个股均支持），字段包括：
    - 代码（symbol + code）；
    - 名称；
    - 最新价、涨跌额、涨跌幅；
    - 可选：今开 / 昨收 / 最高 / 最低 / 成交量。

### 7）实时条件选股

- **条件选股 Tab**
  - 预设策略下拉（strategy）：
    - 箱体突破（`box_breakout`）；
    - 老鸭头（`laoya_head`）；
    - W 底（`w_bottom`）；
    - 出水芙蓉（`chushui_furong`）；
    - 多方炮（`duofang_pao`）；
    - MACD 金叉量价齐升（`macd_gold_volume`）；
    - 业绩大幅预增（`earnings_jump`）；
    - 低市净率低市盈率（`low_pb_pe`，默认选中）；
    - 机构密集调研（`inst_research`）；
    - AH 股比价（`ah_premium`）；
    - 光伏概念（`pv`）；
    - 脑机接口（`brain_machine`）；
    - 储能（`storage`）；
    - AI 智能体（`ai_agent`）。
  - 自定义条件输入框（q，可选）：
    - 当希望测试海通平台上的任意条件时，可直接输入文本；
    - 若同时选择了预设策略 + 填写自定义条件，则**前端会优先使用自定义条件 q**，只把 q 传给后端，不再带上 strategy。
  - 条数（limit）：
    - 默认 50，可调整 1–500。
  - 行为：
    - 若填写了 q：`GET /api/v1/realtime/conditions?q=...&limit=N`；
    - 否则：`GET /api/v1/realtime/conditions?strategy=xxx&limit=N`；
    - 后端调用海通条件接口，统一解析为结构化的股票列表。
  - 结果展示：
    - 列出命中的股票列表，每行包括：
      - 代码（symbol / code）；
      - 名称；
      - 最新价；
      - 最新涨跌幅（百分比，四舍五入两位小数）。

### 8）人气股（同花顺人气榜）

- **人气股 Tab**
  - 表单：
    - 日期（date）：必填，默认填入今日日期；
    - 条数（limit）：前端显示条数控制，默认 50，可调整 1–500。
  - 行为：
    - 将表单转换为：`GET /api/v1/sources/sentiment_popular/list?date=YYYY-MM-DD`；
    - 前端根据 `limit` 对返回列表做截断展示。
  - 结果展示：
    - 每行包括：
      - 日期 + 当日人气排名（rank）；
      - 代码 / 名称；
      - 最新价（last_price）、涨跌幅（last_pct）；
      - 流通市值（circulation_value）；
      - 排名变化（rank_diff，正负号展示）；
      - 上游更新时间（update_time）。

---

## 新增数据源步骤

与原有文档一致：

1. 在 `db.py` 中为新源设计表结构与读写函数。
2. 在 `sources.py` 的 `SOURCES` 中注册：`"new_source_id": { "id", "name", "description", "handlers": ... }`，并在 `_get_handlers` 中返回对应 handlers。
3. 前端 `static/app.js` 中为该 `source_id` 进行：
   - `updateSearchPlaceholder` 中增加占位与 Tab 文案逻辑；
   - 视需要新增按日/按范围查询按钮；
   - 在 `renderCard` 中增加专属渲染函数。

---

## 文件说明

| 文件 | 作用 |
|------|------|
| `static/index.html` | 单页结构：分类 Tab、搜索/盘前/实时行情/条件选股/人气股/定时任务等功能 Tab、各分类专属表单（含机构买卖/异动解读/人气股按日查询按钮） |
| `static/app.js` | 拉取数据源、根据当前分类切换占位文案/表单、提交搜索/盘前/按日查询、渲染快讯 / 题材 / 池子 / 机构买卖 / 异动解读 / 人气股行、实时行情与条件选股、定时任务面板 |
| `static/style.css` | 样式与布局，包含快讯卡片 / 题材卡片 / 池子行 / 机构买卖行 / 异动解读卡片 / 人气股卡片不同视觉样式 |
| `sources.py` | 数据源注册与 handlers 获取（`ths_flash` / `yp_topic` / `xuangubao_pool` / `eastmoney_org_trade` / `emo_mover_interpret` / `sentiment_popular`） |
| `api_routes.py` | `/api/v1/sources` 下统一路由 |
| `query_api.py` | 挂载 sources 路由、定时任务路由、静态资源与首页，负责启动 APScheduler 调度器 |

---

## 定时任务管理

- **存储**：任务与执行日志在 SQLite（与 `fin_data.db` 同库），表 `cron_tasks`、`cron_logs`。
- **调度**：进程内使用 APScheduler，按 Cron 表达式触发；服务启动时自动加载已启用的任务。
- **API**：`GET/POST /api/v1/cron/tasks`、`PATCH/DELETE /api/v1/cron/tasks/{id}`、`POST /api/v1/cron/tasks/{id}/run`、`GET /api/v1/cron/tasks/{id}/logs`、`GET /api/v1/cron/logs/{log_id}`。
- **分类与命令**：任务绑定 `source_id`，执行时由 `cron_store.SOURCE_COMMANDS` 映射到具体命令：
  - `ths_flash` → `crawl_ths_flash.py`
  - `yp_topic` → `crawl_yp_topic.py`
  - `xuangubao_pool` → `crawl_xuangubao_pool.py`
  - `eastmoney_org_trade` → `crawl_eastmoney_org_trade.py`
  - `emo_mover_interpret` → `crawl_emo_mover_interpret.py`

### 典型配置示例

以下示例均为**工作日（周一至周五）北京时间 9:00–16:59 之间按固定分钟间隔执行**：

- **同花快讯**：`source_id=ths_flash`，cron：`*/15 9-16 * * 1-5`（盘中每 15 分钟增量拉取）。
- **优品题材**：`source_id=yp_topic`，cron：`*/53 9-16 * * 1-5`（盘中每 53 分钟刷新一次题材数据）。
- **选股通全**：`source_id=xuangubao_pool`，cron：`*/38 9-16 * * 1-5`（盘中每 38 分钟抓取当日 7 池）。
- **机构买卖（东财）**：`source_id=eastmoney_org_trade`，cron：`*/32 9-16 * * 1-5`（盘中每 32 分钟尝试更新，当日收盘后数据可用时会被覆盖为最新）。
- **情绪异动解读**：`source_id=emo_mover_interpret`，cron：`*/47 9-16 * * 1-5`（盘中每 47 分钟拉取当日情绪异动解读）。
- **人气股（同花顺）**：`source_id=sentiment_popular`，cron：`*/74 9-16 * * 1-5`（盘中每 74 分钟更新当日人气股 TopN）。

