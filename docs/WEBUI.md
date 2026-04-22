# 可视化页面与可扩展架构

本文档说明 Web 查询后台的使用方式，以及多数据源场景下的前后端分层与扩展方式。

> **当前状态**：新版 Claude 风格 SPA 已上线（`/` 路径），旧版单页面保留在 `/legacy`。日常使用走新版，本文第 1 节主讲新版，历史设计在附录保留参考。

## 0. 启动与访问

```bash
# 安装依赖
bash deploy.sh install

# 启动（systemd 守护推荐）
bash deploy.sh start               # 或 systemctl start fin-data
```

浏览器访问 `http://<host>:8000/` 自动跳新版 SPA；`/legacy` 可访问旧单页面版本。

## 1. 新版 SPA（Claude 暖色调）🆕

### 1.1 调色板与字体

- 暖奶油底色 `#F5F3EE` + 赭橙主色 `#C96442`；浅暖米侧栏与主区同色系
- 标题衬线字体 `Copernicus → Source Serif 4 → Iowan → Georgia → Songti SC`
- 正文人文无衬线 `Geist → Inter → 系统字体`
- 暗色模式用暖深棕 `#262624`，`☀️/🌙` 一键切换（`html[data-theme]` 驱动，`sessionStorage` 持久化）

### 1.2 导航结构

```
┌─────────────────────────────────┐
│ Sidebar (light cream)           │
│  📊 总览        page_dashboard.js │
│  🔍 检索        page_search.js   │
│  📈 策略        page_strategy.js │
│  🎯 条件选股    page_conditions.js│
│  🏆 龙头        page_leaders.js  │
│  💰 交易        page_trade.js    │
│  🥇 贵金属      page_precious.js │
│  ⚙️ 系统        page_system.js   │
│                                 │
│  状态点 · 运行正常              │
└─────────────────────────────────┘
```

移动端（<768px）自动切换为底部 tab bar；侧栏变成抽屉，顶栏 ☰ 切换。

### 1.3 页面能力

| 页面 | 主要内容 |
|------|---------|
| **总览** | 三大指数实时卡片 · 市场情绪（五因子）+ 操作建议 + 📄 查看完整报告 + Cookie 失效横幅 · 红K线 TOP8 · 最新快讯 5 条 · **热门题材 5 条（点击弹窗显示成分股明细）** |
| **检索** | 7 个数据源统一检索（`ths_flash` / `yp_topic` / `xuangubao_pool` / `eastmoney_org_trade` / `emo_mover_interpret` / `sentiment_popular` / `jin10`），支持按日 / 关键词 / 7 个涨跌池过滤；金十列为"时间 \| 内容"两列 |
| **策略** | 6 个策略（`org_consensus` / `popular_org` / `topic_leaders` / `emo_strength` / `flash_driven` / `industry_leader_consensus`）+ 日期选择 |
| **条件选股** | 调海通 `realtime/conditions`，30+ 预设策略分 6 组（技术形态 / 均线 MACD BOLL / 估值基本面 / 新高新低涨跌幅 / 市值量价 / 主题概念）+ 自定义 q |
| **龙头** | 行业树（290 节点递归）+ 在池龙头表 + 反查 by-stock + 区间 diff |
| **交易** | 持仓/成交/批次三 tab + 3 个管理动作（🔄 刷新最新价 / ▶️ 执行选股 / ⏹ 平仓到期，**受密码闸门**） |
| **贵金属** | 黄金 / 白银 / 铂 / 钯 / 铜 / T+D 等实时行情 |
| **系统** | 健康检查 + 定时任务面板（**进入即毛玻璃密码闸门**）+ 红K线排行（summary badge + 连续红 / 30日红 / 30日涨幅三排序） |

### 1.4 密码闸门（管理操作）

环境变量 `FIN_DATA_ADMIN_PASSWORD` 必须设置。受保护的操作：

- 定时任务：新增 / 编辑 / 启用停用 / 执行 / 日志查看 / 删除
- 模拟交易：刷新最新价 / 执行选股 / 平仓到期

流程：
1. 进入系统→定时任务面板，**整个面板被毛玻璃遮罩**，居中"🔒 定时任务受保护"卡要求密码
2. 输入 → 后端 `hmac.compare_digest` 比对 → 通过则解锁
3. `sessionStorage` 缓存密码，本标签页内后续动作免输；401 自动清缓存重问
4. 服务端未配置环境变量 → 503 `服务端未配置管理密码`

### 1.5 文件分布

```
static/
├── new_index.html          6 页 SPA 骨架 + 版本号破缓存
├── new_app.js              SPA 路由 / 主题 / api / apiAdmin / 密码模态
├── new_style.css           Claude 暖色调 + 毛玻璃 / modal / badge / table
├── page_dashboard.js       总览
├── page_search.js          检索
├── page_strategy.js        策略
├── page_conditions.js      条件选股
├── page_leaders.js         龙头
├── page_trade.js           交易
├── page_precious.js        贵金属
└── page_system.js          系统（定时任务闸门 + 红K）
```

### 1.6 缓存策略

- HTML 响应头 `Cache-Control: no-cache, no-store, must-revalidate`（每次拿最新）
- CSS/JS 全部带 `?v=<version>` 版本号，版本号变化时浏览器自动重取
- 做破坏性改动时递增 `new_index.html` 的版本号即可

---

## 2. 旧版（`/legacy`）

> 保留可访问但不再迭代；`static/index.html` + `static/app.js` + `static/style.css`。
> 启动方式同上，旧版 URL：`http://<host>:8000/legacy`。

旧版的 Tab 含「同花快讯 / 优品题材 / 选股通全 / 机构买卖（东财） / 情绪异动解读 / 人气股 / 模拟交易 / 定时任务 / 金十数据 / 行业龙头」。新版已全部对齐（部分功能重新分组到"检索"、"交易"、"龙头"、"系统"），若需查历史截图请看这个路径。

---

## 附录：历史架构图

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

