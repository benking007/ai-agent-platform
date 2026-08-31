# myfund（暂定名）产品需求说明书（PRD）

> 版本：v0.1（首期 M1–M5 范围）
> 状态：草案，待评审
> 落盘：/root/.agim-workspaces/users/usr_91b202bfdbfc/agim/PROJECTS/myfund-prd.md
> 上游依据：`portwise-ui-visual-analysis.md`（UI 视觉规范）、`fin-data-api-catalog.md`（fin-data 端点目录）

---

## 目录

1. 产品概述（定位 / 目标用户 / 核心价值主张）
2. 功能模块总览
3. 用户注册与登录
4. UI 风格与视觉规范（参考截图）
5. 快速诊断模块（chat）技术方案
6. 金融数据依赖（fin-data 端点）
7. 第一期范围（Scope of v1）
8. 技术架构
9. 数据模型
10. 非功能需求（NFR）
11. 里程碑与验收标准（M1–M5）
12. 风险与开放问题
13. 附录：端点映射速查

---

## 1. 产品概述

### 1.1 产品定位

myfund（暂定名，UI 截图内呈现为「myfund Pro」）是一款面向**个人投资者**的 AI 投研监控产品，构建于 ai-agent-platform 仓库下的 fin-data 数据服务之上。核心体验为「**自然语言提问 + 免写代码**」：

- 用户用一句话（如「帮我拆一只股票」「盘前帮我解读自选股」）即可获得 AI 结构化投研解读；
- 用户无需写任何代码/脚本，即可把「盯盘 / 条件提醒 / 定时复盘 / 组合体检」配置成**后台自动化任务**，由系统独立执行。

产品定位一句话：**把「盯股票、盯基金、盯组合、定时复盘」变成可配置、可自动执行、会用自然语言回复的 AI 助手。**

### 1.2 目标用户

| 用户画像 | 特征 | 核心诉求 |
|---|---|---|
| 个人价值投资者 | 有自选股/基金清单，低频但重深度 | 快速获得估值/财务/研报/资金流的综合诊断 |
| 上班族散户 | 没时间盯盘，希望定时复盘 | 盘前/盘后自动生成解读，推送消息 |
| 组合型基民 | 持有多只基金 | 基金净值/持仓穿透/重叠抱团分析 |
| 技术面用户 | 关注均线/RSI/MACD 等条件 | 条件触发提醒，无需盯盘 |

非目标用户：机构级合规投研团队（本产品不做合规报告、不做买卖建议输出责任承接）。

### 1.3 核心价值主张

1. **自然语言即入口**：免学 API、免写代码，问一句即得诊断。
2. **自动化盯盘**：把监控从「人盯」变成「系统独立执行、到点提醒」。
3. **多标的统一**：A 股 / 港股 / 美股 / ETF / 基金在同一自选池统一管理。
4. **只讲事实，不做荐股**：输出「发生了什么 / 为何重要 / 今天观察什么」，明确不提供买卖建议。

### 1.4 竞品定位区分（简述）

- vs 通用券商 App：myfund 强调 AI 对话式诊断与自建自动化，而非交易下单。
- vs 传统量化脚本：免写代码、自然语言配置，面向非技术用户。

---

## 2. 功能模块总览

| 模块 | 代号 | 一期（M1–M5） | 说明 |
|---|---|---|---|
| 快速诊断 | chat | ✅ 核心 | 自然语言提问 + AI 报告 |
| 自选股 | watchlist-stock | ✅ | 自选股管理 + 看板行情 |
| 自选基金 | watchlist-fund | ✅ | 自选基金管理 + 看板行情 |
| 自动化 | automation | ✅ 基础 | 定时/条件触发任务 |
| 消息通道 | message-channel | ⏳ 占位 | 配置项占位，一期不接真实推送 |
| 注册 | auth-register | ✅ | 用户名密码自行注册 |
| 登录 | auth-login | ✅ | Google OAuth + 用户名密码 |
| 订阅 | subscription | ✅ 基础 | 订阅状态字段 + 权益占位 |

> 一期范围详见第 7 章。message-channel 一期为「配置占位」（可建配置、展示状态），真实多渠道推送（邮件/Webhook/IM）在后续版本接入。

### 2.1 各模块核心能力

**快速诊断（chat）**
- 输入：自然语言（标的名称/代码 + 问题）。
- 输出：结构化 AI 报告（主题 → 分段解读 → 支撑数据/图表 → 免责提示）。
- 会话：多轮追问，会话历史可回看。
- 载体：chat_session 会话管理，报告可归档。

**自选（股/基）**
- 添加/删除标的（支持代码或名称联想搜索，覆盖 A 股/港股/美股/ETF/基金）。
- 看板行情：一次拉取自选池全部实时行情，现价/涨跌/成交量。
- 个股详情：K 线、估值、资金流、财务、研报、公告、F10。
- 基金详情：净值走势、分红、持仓穿透、经理/公司面。

**自动化**
- 模板：W1 盯到某个时点 / W2 按我的理由盯 / W3 条件触发提醒 / W4 组合定期体检 / W5 产业链盯梢 / W6 我的定时研报。
- 配置：任务名称 / 任务说明 / 计划类型（单次·重复）/ 频率 / 时间 / 时区（Asia/Shanghai，存储 UTC）。
- 执行：后台独立执行，不等待输入或审批。

**消息通道**
- 一期占位：通道类型字段（email/webhook/IM）、配置表单、启停状态。

**订阅**
- 免费档（一期）+ 付费档占位；订阅权益绑定功能开关（如自动化任务数量上限）。

---

## 3. 用户注册与登录

### 3.1 注册方式

1. **用户名 + 密码自行注册**（本地账号）
   - 字段：邮箱（可选，用于找回）、用户名、密码。
   - 密码规则：≥8 位，含字母与数字。
   - 密码存储：`pbkdf2` 加盐哈希（`pbkdf2_hmac('sha256', password, salt, iterations)`，迭代数 ≥ 260000），**不落明文**。
2. **Google 账号直接登录**（OAuth 2.0）
   - 首次 Google 登录自动创建本地 user 记录（以 Google sub/email 绑定）。
   - 使用 `state` 参数防 CSRF（随机生成、会话内校验、一次性）。

### 3.2 登录与会话

- 登录成功签发 JWT access token（过期 24h）+ refresh token（过期 30d，可选）。
- 前端 SPA 将 token 存于内存 / 受控 local storage；每次请求 `Authorization: Bearer <token>`。
- 支持 Google 登录与本地账号两套登录入口；同一邮箱若已存在本地账号，Google 登录时提示合并或关联。

### 3.3 验收要点

- 本地注册→登录→进入首页全链路可用。
- Google 登录跳转 OAuth → 回调 → 建号/登录 → 进入首页。
- 错误密码/未知用户有明确错误提示；无 CSRF state 或 state 不匹配时拒绝回调。

---

## 4. UI 风格与视觉规范（参考截图）

> 完整视觉分析见 `portwise-ui-visual-analysis.md`（8 张截图）。本节提炼为 PRD 可执行的规范。

### 4.1 设计 Token

| Token | 值 |
|---|---|
| 主强调色（品牌绿） | `#00BD7D` |
| 浅一级绿 | `#38C995` / `#57CFA1` |
| 侧栏激活绿 | 约 `#50AE80` |
| 页面背景 | `#FCFCFC` |
| 主内容背景 | `#FAFAFA` |
| 顶栏 | `#FEFEFE` |
| 侧栏 | `#F7F7F7` |
| 分隔/描边 | `#E7E7E8` |
| 输入框填充 | `#F2F2F2`，描边 `#E3E3E3` |
| 主文字 | `#141414` / `#3F3F40` |
| 次级文字 | `#707070` / `#9C9C9C` / `#8A8A8A` |
| 卡片 | 白底 `#FFFFFF`，圆角 8–12px，轻微阴影 + 淡描边 |
| 涨跌色 | 涨=绿 `#00BD7D` 系，跌=红 |

### 4.2 布局结构

- 顶栏（白底）：左 logo「myfund」，中偏右搜索/提问框（占位「+ 问问股票、趋势或异动…」），右「myfund Pro」徽标。
- 左侧栏（约 250px，浅灰 `#F7F7F7`）：新任务（绿高亮入口）· 自选股 · 自动化 · 消息渠道 · 分组「最近」· 底部用户块。
- 主区：顶栏 → 侧栏 → 内容区。

### 4.3 页面清单（一期实现）

| # | 页面 | 类型 | 要点 |
|---|---|---|---|
| 1 | 首页 / 任务配置引导（W1–W6 模板卡） | 向导首页 | 3×2 模板卡网格，引导语「需要我帮你拆一只股票吗？」 |
| 2 | 任务配置细节表单 | 表单 | 纵向堆叠：名称/说明/计划类型/频率/时间/时区 |
| 3 | 添加标的弹窗 | 模态 | 输入框 + 联想搜索，支持 A/港/美/ETF 混输 |
| 4 | 条件配置 | 表单 | 条件项（跌破 EMA21、RSI<30 等）+ AND/OR + 触发动作 |
| 5 | 创建自动化 | 表单 | 无人值守语义说明 |
| 6 | 确认/成功态 | 反馈 | 状态徽章 + 实心绿主按钮 |
| 7 | 自选/盯盘看板 | 看板 | 行情头（标的+现价+红绿涨跌）→ 指标卡 → K 线/指标子图 |
| 8 | AI 分析报告 | 阅读 | 主题 → 分段解读 → 支撑数据/图 → 免责提示 |

### 4.4 组件规范

- **按钮**：主按钮 = 实心绿 `#00BD7D` 圆角；次按钮 = 浅灰/描边。
- **输入框**：浅灰填充 `#F2F2F2` + 细描边 `#E3E3E3` + 近方角；占位灰；下拉右侧 ▼；时间控件带时钟图标。
- **卡片**：白底圆角 8–12px + 轻阴影 + 淡描边。
- **表格**：一期页面尽量少用典型表格；详情数据用列表/指标卡呈现。
- **图表**：K 线/折线（绿涨红跌 + 均线）、指标子图（RSI/MACD）。
- **侧栏**：线性小图标 + 文字，激活项绿强调。

### 4.5 交互模式

1. 模板卡选中 → 进配置表单。
2. 模态集中交互（添加标的用遮罩 + 关闭 × + 联想搜索）。
3. 纵向堆叠表单（label 在上、值在下，大留白）。
4. 无人值守语义提示（「独立执行、不等待输入/审批」）。
5. 状态/确认反馈（成功态卡片 + 徽章 + 实心绿主按钮）。
6. 看板（行情头 + 指标卡 + 图）与报告阅读（分段长文 + 免责）。

---

## 5. 快速诊断模块（chat）技术方案

### 5.1 目标

chat 模块从 agim 代码仓库抽取 **harness** 与 **loop** 工程的核心能力，作为 myfund 的「AI 引擎」。用户自然语言问题 → 生产 harness 生成结构化诊断报告 → 回传前端展示。

### 5.2 关键技术约束

- agim 的 harness / loop 核心为 **TypeScript（TS）** 实现。
- Python（FastAPI）**无法直接 import TS**。

### 5.3 实现方式：进程外复用（定案）

采用**进程外复用**，经 **agim CLI + bgjob wrapper** 调用生产 harness：

```
用户提问
  → myfund API (:8002, FastAPI)
    → 落库 chat_session（创建会话/消息）
    → 通过 agim CLI + bgjob wrapper 提交后台任务
      → bgjob 启动生产 harness 进程
        → harness 读取 Loop 会话/审计文件（只读）
        → 生成诊断报告
      → 报告回写 / 落盘
  → 前端轮询/订阅结果 → 展示报告
```

### 5.4 harness 稳定性设计（重点）

1. **崩溃自恢复**
   - 任务经 bgjob 管理，崩溃后 bgjob 记录退出码与日志，可重试/重跑。
   - myfund 侧定时探活：检测到任务异常退出且未产出报告 → 标记失败 → 按策略自动重试（≤N 次，指数退避）。
2. **只读消费 Loop 会话/审计文件**
   - myfund 不修改 harness 内部状态，仅**只读**读取 Loop 会话与审计文件用于报告拼装与回查。
3. **bgjob 日志**
   - 每次 chat 任务保留完整 bgjob 日志（stdout/stderr），用于故障回溯与审计。
4. **超时与熔断**
   - 单次诊断设超时（如 120s）；连续失败触发熔断，避免刷爆 harness。
5. **幂等与去重**
   - 同一 chat_session 内相同问题避免并发重复提交（去重键：session_id + 问题 hash）。

### 5.5 数据流与接口（示意）

| 步骤 | 说明 |
|---|---|
| POST `/chat/sessions` | 创建会话 |
| POST `/chat/sessions/{id}/messages` | 提交问题（触发异步诊断） |
| GET `/chat/sessions/{id}/messages/{mid}` | 轮询诊断状态（pending/running/done/failed） |
| 报告落盘 | 报告文本 + 结构化 JSON 落盘，前端渲染分段解读 |

---

## 6. 金融数据依赖（fin-data 端点）

> 完整目录见 `fin-data-api-catalog.md`。基址 `http://127.0.0.1:8000`，**免鉴权**（仅本机），OpenAPI 406 路径。

### 6.1 一期用到的主要端点

**行情**
- 批量实时：`GET /api/v1/realtime/quotes?symbols=<逗号分隔>`（腾讯 symbol：`sh600519`、`hk00700`、`sh000001`；`codes=` 兼容）。
- 港美股兜底（估值/评级）：`GET /api/v1/web/quote?symbol=00700&market=HK`（yfinance/google_finance）。
- K 线：A股 `tushare/stock/quote/daily`；港股 `tushare/hk/quote/daily`；美股 `tushare/us/quote/daily`；ETF `tushare/etf/daily`；指数 `tushare/index/quote/daily`。

**个股诊断**
- 一键综述（推荐入口）：`GET /api/v1/composite/stock-dossier?code=<6位>&preset=full`（报价+PE/PB+资金流5日+公告+研报+EPS预期+F10+股东）。
- 深挖：估值 `tushare/stock/daily-basic` → 财务 `tushare/fina/indicator`+`fina/income` → 资金流 `aspd/moneyflow/daily120` → 研报/一致预期 `aspd/research/reports`+`aspd/eps-forecast` → 公告 `aspd/announcements` → 定性 `aspd/f10`。

**基金诊断**
- 净值+分红：`tushare/fund/nav` + `tushare/fund/div`。
- 持仓穿透/抱团：`tushare/fund/portfolio` + `composite/fund-overlap`。
- 经理/公司面：`tushare/fund/manager` + `tushare/fund/company` + `tushare/fund/basic`。
- ETF：`tushare/etf/basic` + `tushare/etf/daily` + `tushare/etf/share-size`。

**搜索/参考**
- A股列表（名称→代码反查）：`tushare/stock/basic`。
- 交易日历：`tushare/stock/trade-cal`。

### 6.2 已知限制（一期必须规避）

| 限制 | 规避策略 |
|---|---|
| `composite/fund-dossier` 稳定 500 | **禁用**，用 fund/nav+portfolio+manager 拼装 |
| 港股实时 `hk/quote/realtime` 503 无权限 | 港股实时走 `web/quote`（google_finance） |
| 港股日线 1 次/小时限频 | 缓存 + 节流，避免反复拉取 |
| ETF 实时 `etf/realtime` 无权限 | ETF 实时走腾讯 `realtime/quotes` |
| T+1 延迟（Tushare 日线收盘后落库） | 当日数据以腾讯实时为准 |
| yfinance 限频（web/quote 5s 节流 + 24h 缓存） | 依赖服务端缓存；字段缺失降级提示 |
| ASPD 东财源偶发 503 | 重试 + ≥1s 节流，不批量刷 |
| moneyflow 单位为**元** | 展示换算注意 |
| fund/portfolio 季度更新无日级 | 展示标注数据频率 |

---

## 7. 第一期范围（Scope of v1）

### 7.1 一期包含

1. **自选股**：增删改查 + 看板行情（一次批量拉取实时行情）。
2. **自选基金**：增删改查 + 看板行情（净值）。
3. **快速诊断 chat**：个股/基金自然语言诊断 + AI 报告（基于 stock-dossier + fund 原子端点 + harness）。
4. **基础自动化任务**：定时复盘类模板（W1/W3/W4/W6 至少其一可跑通），后台执行 + 结果回看。
5. **消息通道配置占位**：可建配置、展示启停状态，真实推送后续接入。
6. **注册/登录**：本地账号 + Google OAuth。
7. **订阅**：基础订阅状态字段与免费档权益。

### 7.2 一期不包含

- 真实多渠道消息推送（email/Webhook/IM 实际发送）。
- 交易/下单能力。
- 付费订阅的计费/支付。
- 港股/美股深度诊断（仅行情 + 有限兜底，不做完整 dossier）。
- 移动端原生 App（仅 Web SPA）。

---

## 8. 技术架构

### 8.1 总体架构

```
┌─────────────────────────┐
│  apps/myfund-web (SPA) │  Vite + 前端框架，浅色绿主题
└───────────┬─────────────┘
            │ HTTPS / JSON (JWT Bearer)
┌───────────▼─────────────┐
│ services/myfund        │  FastAPI :8002
│  - auth / chat / watchlist│
│  - automation / channel  │
│  - subscription          │
│  - APScheduler 定时调度    │
└───────┬─────────┬────────┘
        │         │
   ┌────▼───┐  ┌──▼────────────────────┐
   │ MySQL  │  │ fin-data :8000 (只读调用)│ 行情/诊断/基金/搜索
   │ (RDS)  │  │                        │
   └────────┘  └──┬────────────────────┘
   （DB_ENGINE=sqlite 仅回滚）
                  │
        ┌─────────▼────────────┐
        │ agim CLI + bgjob       │ 生产 harness（进程外复用，只读 Loop 文件）
        │  chat 诊断引擎          │
        └───────────────────────┘
```

### 8.2 组件职责

| 组件 | 技术栈 | 职责 |
|---|---|---|
| services/myfund | FastAPI :8002 | 业务 API、鉴权、自选/自动化/订阅、chat 编排 |
| MySQL（默认） | 阿里云 RDS，库名 `myfund`，24 表 | user/watchlist_item/automation_task/message_channel/subscription/chat_session 等；`DB_ENGINE=sqlite` 仅回滚 |
| APScheduler | 进程内调度 | 定时触发自动化任务 |
| JWT | auth 库 | access token 签发/校验 |
| apps/myfund-web | Vite SPA | 前端 UI（按第 4 章规范） |
| fin-data | 已有服务 :8000 | 数据源（免鉴权，仅本机） |
| agim CLI + bgjob | 生产 harness | chat 诊断（进程外复用，崩溃自恢复） |

### 8.3 端口约定

- `8000` = fin-data（已有，勿动）。
- `8002` = services/myfund（新增）。
- 前端 dev server 端口由 Vite 配置（如 5173）。

---

## 9. 数据模型

> 以下为逻辑模型（字段为示意）。**迁移前**按 SQLite + 计划中的 SQLAlchemy/Alembic 描述；**现况**为 FastAPI + `schema_mysql.py` 24 表 + lifespan 幂等建表（无 Alembic），默认 MySQL，`DB_ENGINE=sqlite` 可回滚。权威 DDL 以 `app/schema_mysql.py` 为准。

### 9.1 user

| 字段 | 类型 | 说明 |
|---|---|---|
| id | PK | 主键 |
| username | str(unique, nullable) | 用户名（本地账号） |
| email | str(unique, nullable) | 邮箱 |
| password_hash | str(nullable) | pbkdf2 哈希（本地账号） |
| google_sub | str(unique, nullable) | Google OAuth subject |
| subscription_id | FK(nullable) | 关联订阅 |
| created_at / updated_at | datetime | 时间戳 |

### 9.2 watchlist_item

| 字段 | 类型 | 说明 |
|---|---|---|
| id | PK | 主键 |
| user_id | FK → user | 归属用户 |
| symbol | str | 统一 symbol（sh600519 / hk00700 / AAPL / 510300.SH 等） |
| asset_type | str | stock / fund / etf / index |
| name | str | 标的名称 |
| market | str | A / HK / US |
| sort_order | int | 排序 |
| created_at | datetime | 时间戳 |

### 9.3 automation_task

| 字段 | 类型 | 说明 |
|---|---|---|
| id | PK | 主键 |
| user_id | FK → user | 归属用户 |
| name | str | 任务名称 |
| description | str | 任务说明 |
| template | str | W1–W6 模板代号 |
| schedule_type | str | once / recurring |
| frequency | str | daily / weekly / custom |
| run_at | str | 执行时间（本地 08:30，存 UTC） |
| timezone | str | 默认 Asia/Shanghai |
| conditions | json | 条件触发配置（W3） |
| targets | json | 关联标的（watchlist_item ids） |
| status | str | active / paused / done |
| last_run_at / next_run_at | datetime | 上次/下次执行 |
| created_at / updated_at | datetime | 时间戳 |

### 9.4 message_channel

| 字段 | 类型 | 说明 |
|---|---|---|
| id | PK | 主键 |
| user_id | FK → user | 归属用户 |
| channel_type | str | email / webhook / im（一期占位） |
| config | json | 通道配置 |
| enabled | bool | 启停 |
| created_at / updated_at | datetime | 时间戳 |

### 9.5 subscription

| 字段 | 类型 | 说明 |
|---|---|---|
| id | PK | 主键 |
| user_id | FK → user | 归属用户 |
| plan | str | free / pro（一期 free） |
| status | str | active / expired / cancelled |
| started_at / expires_at | datetime | 生效/到期 |
| created_at | datetime | 时间戳 |

### 9.6 chat_session

| 字段 | 类型 | 说明 |
|---|---|---|
| id | PK | 主键 |
| user_id | FK → user | 归属用户 |
| title | str | 会话标题（首个问题摘要） |
| status | str | active / archived |
| created_at / updated_at | datetime | 时间戳 |

### 9.7 chat_message（随 chat_session 附带）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | PK | 主键 |
| session_id | FK → chat_session | 归属会话 |
| role | str | user / assistant |
| content | text | 消息正文（用户问题或 AI 报告） |
| report_json | json(nullable) | 结构化报告 |
| status | str | pending / running / done / failed |
| dedup_key | str | 去重键（session+问题 hash） |
| bgjob_id | str(nullable) | 关联 bgjob 任务 |
| created_at | datetime | 时间戳 |

---

## 10. 非功能需求（NFR）

### 10.1 稳定性（harness 崩溃自恢复 + bgjob 日志）

- 所有 chat 诊断经 bgjob 管理，崩溃可回溯（退出码 + 日志）。
- 任务异常退出且无报告产出 → 标记 failed → 自动重试（≤3 次，指数退避）。
- 每次任务保留完整 bgjob 日志（stdout/stderr），供审计与排障。
- 单次诊断超时 120s；连续失败熔断，避免刷爆 harness。
- 自动化任务失败同样落 bgjob 日志，前端展示失败原因。

### 10.2 限频规避

- **批量行情一次拉取**：自选看板用 `realtime/quotes?symbols=<全部，逗号分隔>`，一次请求拿全，禁止逐标的循环请求。
- **dossier 节流**：`composite/stock-dossier` 与 `web/quote` 走服务端节流 + 缓存（复用 fin-data 的 5s 节流/24h 缓存），避免重复调用。
- 港股日线（1 次/小时限频）做本地缓存 + 短 TTL 节流。
- ASPD 东财源失败重试 + ≥1s 间隔，不批量刷。

### 10.3 安全

- **密码哈希**：pbkdf2（sha256，≥260000 迭代）+ 随机盐，禁止明文/弱哈希（md5/sha1）。
- **JWT 过期**：access token 24h 过期，refresh 30d；校验签名与过期时间。
- **Google OAuth state 防 CSRF**：随机 state 会话内一次性校验。
- **免鉴权 fin-data 的暴露控制**：fin-data 仅绑定 127.0.0.1，myfund 作为唯一访问方；若未来跨机部署需自建网关（key/IP 白名单），本期内不暴露 fin-data 到公网。
- 输入校验：symbol 白名单/格式校验，防注入；chat 问题长度上限。

### 10.4 其他

- **可用性**：核心读链路（看板行情）目标 p95 < 500ms（依赖 fin-data 缓存）。
- **可观测**：结构化日志（含 request_id / user_id / bgjob_id），关键指标打点。
- **可维护**：建表由 lifespan `init_db()` 幂等执行（`schema_mysql.py`）；无 Alembic。双引擎兼容见 `docs/myfund-architecture.md`。后端代码分层（router / service / repository / model）。
- **兼容性**：SPA 支持现代浏览器（Chrome/Edge/Safari 近两年版本）。

---

## 11. 里程碑与验收标准（M1–M5）

> 至少 3 轮验收（验收轮次 A/B/C 贯穿 M1–M5）。每轮验收覆盖对应功能与非功能检查项。

### 验收轮次总览

| 轮次 | 覆盖里程碑 | 重点 |
|---|---|---|
| 验收 A | M1–M2 | 注册登录 + 自选看板可跑 |
| 验收 B | M3–M4 | chat 诊断 + 自动化可跑 + harness 稳定性 |
| 验收 C | M5 | 消息通道占位 + 全量 NFR + 回归 |

### M1 · 项目骨架与认证

**范围**：services/myfund 骨架（FastAPI + MySQL 双引擎，无 Alembic；**迁移前**草案写 FastAPI + SQLite + Alembic）、apps/myfund-web 骨架（Vite SPA）、JWT、注册登录（本地 + Google OAuth）、订阅基础字段。

**验收标准**
1. 后端可启动于 :8002（**现况 8010**），`init_db()` 幂等建表（**迁移前**写「SQLite 迁移可执行」），`/openapi.json` 可用。
2. 本地注册 → 登录 → 拿到 JWT → 访问受保护接口成功。
3. Google OAuth 全链路可用；无/错 state 回调被拒绝（CSRF 校验生效）。
4. 密码以 pbkdf2 哈希落库，库内无明文；JWT 过期后访问被拒。
5. 前端登录页/注册页/首页骨架可渲染，遵循第 4 章视觉规范。

### M2 · 自选股/自选基金看板

**范围**：watchlist_item CRUD、添加标的弹窗（联想搜索）、看板行情（批量实时）、个股/基金详情入口。

**验收标准**
1. 添加标的弹窗支持代码/名称搜索（A 股/港股/美股/ETF/基金混输识别）。
2. 自选看板一次请求拉取全部自选实时行情（`realtime/quotes` 批量），现价/涨跌正确（绿涨红跌）。
3. 基金看板展示净值（`fund/nav`）。
4. 删除/排序/分组基本操作可用，数据正确持久化。
5. 限频验证：看板刷新为批量请求（单次），无逐标的循环请求。

### M3 · 快速诊断 chat

**范围**：chat_session/chat_message 模型、chat 编排（agim CLI + bgjob 调生产 harness）、个股/基金诊断、AI 报告展示。

**验收标准**
1. 用户提交自然语言问题 → 创建会话 → 异步诊断 → 前端展示结构化报告（分段解读 + 免责提示）。
2. 个股诊断基于 `stock-dossier`（preset 可配置）+ 深挖端点；基金诊断基于 fund 原子端点（**不得调用 fund-dossier**）。
3. harness 崩溃自恢复：模拟任务异常退出 → 标记 failed → 自动重试成功或明确失败提示。
4. 每次诊断保留 bgjob 日志（含退出码），可回溯。
5. 多轮追问上下文可用（同 session 关联）。

### M4 · 基础自动化任务

**范围**：automation_task CRUD、模板（至少 W1/W3/W6）、APScheduler 调度、执行与结果回看。

**验收标准**
1. 可创建自动化任务（名称/说明/计划类型/频率/时间/时区），存储 UTC、展示 Asia/Shanghai。
2. 定时任务到点触发（APScheduler），执行诊断，结果可回看。
3. 无人值守语义：任务独立执行，不等待输入/审批。
4. 条件触发类（W3）至少一个条件可配（如跌破 EMA21 / RSI<30）。
5. 任务失败落 bgjob 日志并展示失败原因。

### M5 · 消息通道占位 + 收尾

**范围**：message_channel 占位配置、订阅权益开关、NFR 全量回归、性能与安全复测。

**验收标准**
1. 消息通道可建配置（类型/参数）、展示启停状态；明确一期不真实推送。
2. 订阅字段与免费档权益生效（如自动化任务数量上限）。
3. NFR 回归：限频（批量行情/dossier 节流）、安全（密码哈希/JWT/CSRF）、harness 稳定性全量通过。
4. 端到端回归：注册登录 → 自选 → chat 诊断 → 自动化 → 消息通道占位全链路无阻塞。
5. 文档与部署脚本齐备，可一键启动 services/myfund + apps/myfund-web。

---

## 12. 风险与开放问题

| # | 风险/问题 | 影响 | 建议 |
|---|---|---|---|
| 1 | harness 进程外复用的性能与并发上限 | chat 高并发时诊断延迟 | 一期限并发，队列化，后续评估常驻 harness 服务 |
| 2 | fin-data 免鉴权仅本机 | 部署耦合 | 一期同机部署；跨机需网关（后续） |
| 3 | fund-dossier 500 未定位 | 基金诊断需拼装原子端点 | 一期用 fund/nav+portfolio+manager 拼装，不依赖 dossier |
| 4 | Tushare 港股/ETF 实时受限 | 港股/ETF 实时数据不可靠 | 走 `web/quote`（google_finance）与腾讯实时兜底 |
| 5 | 自动化调度与 Web 进程生命周期耦合（APScheduler 进程内） | 服务重启丢调度状态 | 一期进程内调度 + 持久化 next_run_at，重启后恢复；后续可上独立 scheduler |
| 6 | Google OAuth 需申请凭据 | 联调依赖外部配置 | 提前准备 OAuth client id/secret（环境变量注入） |
| 7 | chat 报告合规（不做买卖建议） | 法律/合规 | 报告模板强制免责声明，输出审查 |

---

## 13. 附录：端点映射速查

| 功能 | 端点 |
|---|---|
| 自选看板批量实时 | `GET /api/v1/realtime/quotes?symbols=…` |
| 港美股估值/评级兜底 | `GET /api/v1/web/quote?symbol=…&market=…` |
| 个股一键综述 | `GET /api/v1/composite/stock-dossier?code=…&preset=…` |
| 个股估值 | `GET /api/v1/tushare/stock/daily-basic` |
| 个股财务 | `GET /api/v1/tushare/fina/indicator` + `/fina/income` |
| 个股资金流 | `GET /api/v1/aspd/moneyflow/daily120` |
| 个股研报/预期 | `GET /api/v1/aspd/research/reports` + `/aspd/eps-forecast` |
| 个股公告/F10 | `GET /api/v1/aspd/announcements` + `/aspd/f10` |
| 基金净值/分红 | `GET /api/v1/tushare/fund/nav` + `/fund/div` |
| 基金持仓/重叠 | `GET /api/v1/tushare/fund/portfolio` + `/composite/fund-overlap` |
| 基金经理/公司 | `GET /api/v1/tushare/fund/manager` + `/fund/company` + `/fund/basic` |
| ETF | `GET /api/v1/tushare/etf/basic` + `/etf/daily` + `/etf/share-size` |
| 名称→代码反查 | `GET /api/v1/tushare/stock/basic` |
| 交易日历 | `GET /api/v1/tushare/stock/trade-cal` |
| ⛔ 禁用 | `GET /api/v1/composite/fund-dossier`（稳定 500） |

---

> 本 PRD 为草案，覆盖运营方确认的 11 项要求。评审通过后进入 M1 实施。
