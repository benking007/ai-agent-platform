# OpenClaw System Dashboard

OpenClaw 系统监控面板，提供统一的 Web UI 查看插件、技能、Cron 任务、子 Agent、内存、白猪系统、系统资源等运行状态。**同时内嵌 fin-data 金融数据前端（fin-Agent 财经面板）**，与系统管理页共用 `:8001`。

- **端口**: `8001`（独立服务，与 fin-data `:8000` 分开）
- **技术栈**: Python [FastAPI](https://fastapi.tiangolo.com/) + 纯 HTML/CSS/JS（无构建步骤）
- **启动**: `python3 server.py`（自动加载所有 API 路由）
- **访问**: `http://localhost:8001`

---

## 页面地图（fin-data 财经面板，static/findata/）

fin-data 前端已并入 dashboard（2026-05 起，`b523da2`），由 `static/findata/new_index.html` + `new_app.js` 组成 SPA，侧边导航按市场分类，入口 `http://localhost:8001/#/<分类>/<页面>`。页面脚本按 `page_*.js` 组织：

| 分类 | 页面 | 脚本 |
|------|------|------|
| **A股** | A股市场看板（指数/温度计/轮动/涨停复盘/情绪周期/智能日报） | `page_a_share.js` |
| A股 | 总览 / 数据全景 | `page_dashboard.js` / `page_panorama.js` |
| A股 | 检索 / ASPD 直连 / 条件选股 | `page_search.js` / `page_aspd.js` / `page_conditions.js` |
| A股 | 策略 / 龙头 / 个股报告(OnePage) / 交易 | `page_strategy.js` / `page_leaders.js` / `page_onepage.js` / `page_trade.js` |
| **美股** | 美股看板 / 美股温度 / 美股数据 | `page_us_board.js` / `page_us_temp.js` / `page_query.js` |
| **港股** | 港股看板 / 港股数据 | `page_hk_board.js` / `page_query.js` |
| **基金** | 基金市场看板 / iFund | `page_fund_market.js` / `page_ifund.js` |
| **宏观** | 宏观分析 / 国家队监控(共振) / 宏观数据 | `page_macro.js` / `page_resonance.js` / `page_query.js` |
| **商品** | 贵金属（沪金主力/资金持仓/库存/比价） | `page_precious.js` |
| **债券** | 债券看板 / 债券数据 | `page_bond.js` / `page_query.js` |
| **管理** | 数据大盘 / 任务 / 采集监控 / 系统 | `page_data_board.js` / `page_jobs.js` / `page_cron_monitor.js` / `page_system.js` |

> 财经面板请求经 `server.py` 的 `/api/findata/*` 反向代理回 fin-data `:8000`；交互细节见 fin-data 侧 `docs/`（另一份文档，本 README 不重复）。系统管理页（总览/白猪/Agents/Cron/记忆/技能/文档/系统）见下文「功能页面」。

---

## 架构概览

```
extensions/system-dashboard/
├── server.py              # FastAPI 入口，路由注册，静态文件服务
├── openclaw.plugin.json   # OpenClaw 插件清单
├── README.md              # 本文件
├── api/                   # 后端 API 模块（每个领域一个文件）
│   ├── white_pig.py       # 白猪系统：卡查询、积分、统计
│   ├── agents.py          # Agent 管理
│   ├── cron.py            # Cron 任务
│   ├── memory.py          # 记忆系统
│   ├── skills.py          # 技能目录
│   ├── system.py          # 系统资源、插件、端口
│   ├── alerts.py          # 告警引擎（按需检测）
│   ├── audit.py           # 审计日志
│   └── sse.py             # SSE 心跳（30s）
├── static/                # 前端静态资源
│   ├── index.html         # 主页面 + Shell
│   ├── app.js             # 全局 JS（导航、刷新、SSE）
│   └── pages/             # 每个 Tab 的 JS 模块
│       ├── dashboard.js   # 总览
│       ├── finance.js     # 财经（跳转到 fin.iclaw.host）
│       ├── white-pig.js   # 白猪系统
│       ├── agents.js      # Agent
│       ├── cron.js        # Cron
│       ├── memory.js      # 记忆
│       ├── skills.js      # 技能（含弹窗预览）
│       ├── docs.js        # 文档
│       └── system.js      # 系统
```

---

## 功能页面

### 1️⃣ 总览（Overview）
- **路由**: `/` → `dashboard.js`
- 系统健康检查：fin-data 状态、CPU/内存/磁盘/负载
- 核心计数：技能数、扩展数、Agent 数、记忆文件数
- 最近 Cron 运行状态
- 外部链接：`https://fin.iclaw.host/`

### 2️⃣ 财经（Finance）
- **路由**: `/page/finance` → `finance.js`
- 展示 fin-data 服务的健康状态（延迟、端口）
- 点击跳转到 `https://fin.iclaw.host/` 查看完整财经面板

### 3️⃣ 文档（Docs）
- **路由**: `/page/docs` → `docs.js`
- 浏览 OpenClaw 文档目录下的 Markdown 文件
- 目录在前（按名称排序），文件在后（按修改时间降序）
- 点击文件可内联预览（Markdown 渲染）

### 4️⃣ 白猪系统（White Pig）
- **路由**: `/page/white-pig` → `white-pig.js`
- 三个子标签页：

#### 概览
- 总卡数 / 活跃卡数 / 过期卡数
- 即将过期倒计时（7天内）
- 今日新增 / 总账号 / 积分总额 / 今日变动
- 卡类型分布图 + 权限等级分布图

#### 卡列表
- 分页表格（每页 15 条）：账号、关联账号、绑定IP、类型、权限、状态、过期时间、备注
- **搜索**: 支持按 `aothkey`（账号）、`bindacct`（关联账号）、`bindip`（IP）、`memo`（备注）模糊搜索
- **清除**: 清空搜索关键词，恢复全量数据

#### 积分记录
- 分页列表（每页 20 条）：ID、账号、变动值、备注、时间

#### 状态定义（对照数据库字典）

| state | 含义 | Badge 颜色 |
|-------|------|-----------|
| `-1`  | 未激活 | 🟡 警告色 |
| `0`   | 正常   | 🟢 绿色 |
| `1`   | 关联卡 | 🟠 强调色 |
| `2`   | 禁用   | 🔴 红色 |
| `3`   | 被关联卡 | 🟡 警告色 |
| `4`   | 已回收 | 🔴 红色 |

#### 数据库说明
- `bindip`：白猪卡主表（1814 行，1467 张活跃）
- `aothuser`：用户表（3085 行）
- `tokens`：积分总额表（约 2388 万）
- `tokens_records`：积分变动记录（588 条）
- `aothkey` = 账号（账号字段）
- `bindacct` = 关联账号（存储字符串 `'None'` 而非 SQL NULL）

### 5️⃣ Agents
- **路由**: `/page/agents` → `agents.js`
- 列出所有 Agent 目录
- 显示 context.md 是否存在、会话数、最后活跃时间

### 6️⃣ Cron
- **路由**: `/page/cron` → `cron.js`
- 列出 jobs.json 中所有任务
- 显示每个任务最近的运行状态（成功/失败/错误信息）
- 可查看运行摘要

### 7️⃣ 记忆（Memory）
- **路由**: `/page/memory` → `memory.js`
- 分类统计：自动生成 vs 手动写入
- 文件列表：时间线、状态标注（候选/活跃/归档/热/温/中/冷/关键/高/中/低）
- 文件内容预览

### 8️⃣ 技能（Skills）
- **路由**: `/page/skills` → `skills.js`
- 总览：101 个技能，10 个分类
- 网格卡片展示（每张卡片含名称、描述、分类、文件数、是否有文档）
- **弹窗预览**：点击卡片 → 居中模态框 → 加载 SKILL.md 或 README.md → Markdown 渲染

### 9️⃣ 系统（System）
- **路由**: `/page/system` → `system.js`
- 插件列表（来自 extensions/）
- 资源监控（通过 `psutil` 获取）
- 端口监听检测

---

## API 路由一览

| 前缀 | 功能 | 文件 |
|------|------|------|
| `/api/dashboard/status` | 系统总览状态 | `server.py` |
| `/api/finance/*` | 财经数据代理 | `server.py` |
| `/api/docs/*` | 文档浏览 | `server.py` |
| `/api/white-pig/*` | 白猪系统 | `api/white_pig.py` |
| `/api/agents/*` | Agent 管理 | `api/agents.py` |
| `/api/cron/*` | Cron 任务 | `api/cron.py` |
| `/api/memory/*` | 记忆系统 | `api/memory.py` |
| `/api/skills/*` | 技能目录 | `api/skills.py` |
| `/api/system/*` | 系统资源 | `api/system.py` |
| `/api/alerts/*` | 告警引擎 | `api/alerts.py` |
| `/api/audit/*` | 审计日志 | `api/audit.py` |
| `/api/sse` | SSE 心跳 | `api/sse.py` |

---

## 核心设计决策

### 深色主题
- 使用 CSS 变量：`--bg-card`、`--accent`、`--border`、`--text` 等
- 无需切换，默认深色

### 数据库查询
- 统一使用 `database_config.create_mysql_connection()`
- 所有 SQL 查出来的 `bindacct` 字段，`'None'` 字符串在 API 层统一过滤，前端不处理原始值
- API 响应从不暴露原始 SQL 错误

### 分页
- 前端传 `page` / `page_size` 参数
- API 返回 `total` / `totalPages` 用于前端翻页

### 告警引擎
- 按需检测（非后台线程）：`/api/alerts/check`
- 前端每 2 分钟轮询一次
- 检查项目：Cron 连续失败、Agent 会话异常

### SSE
- `StreamingResponse` 实现
- 每 30 秒发送心跳保持连接
- 无需外部 Pub/Sub

---

## 常见操作

### 启动
```bash
cd /root/workspace/ai-agent-platform/apps/dashboard
source /root/workspace/ai-agent-platform/services/fin_data/.venv/bin/activate
nohup python3 server.py > /tmp/dashboard.log 2>&1 &
```

Dashboard 会从 `services/fin_data/.env`（可用 `FIN_DATA_ENV_FILE` 覆盖）
读取 `FIN_DATA_ADMIN_PASSWORD`，用于服务端代理
`/api/v1/admin/stats/usage` 和采集监控的两个只读 GET（`/api/v1/cron/monitor`、
`/api/v1/cron/monitor/{task_id}/logs`）；管理密码不会下发浏览器。
`#api-probe` 每次探测都要在页面上填写 API Key，不读服务端密钥。密钥只留在当前浏览器的
localStorage，刷新后填回密码框；清空输入再探测会忘掉。不写日志，不进仓库，也不放到服务端。
各接口只用自己的文档示例参数，一次只请求一个，两次之间大约间隔 1 秒。网关默认 `https://api.invstbot.com`，
可用 `OPEN_PLATFORM_BASE_URL` 或 `COMPAT_PUBLIC_ORIGIN` 改成允许的地址。

### 重启
```bash
kill $(lsof -t -i:8001) 2>/dev/null
sleep 1
cd /root/workspace/ai-agent-platform/apps/dashboard && \
  source /root/workspace/ai-agent-platform/services/fin_data/.venv/bin/activate && \
  nohup python3 server.py > /tmp/dashboard.log 2>&1 &
```

### 查看日志
```bash
tail -f /tmp/dashboard.log
```

### 健康检查
```bash
curl -s http://localhost:8001/api/dashboard/status | python3 -m json.tool
```

---

## 迭代记录

| 阶段 | 内容 |
|------|------|
| Phase 1 | 总览、财经、文档预览 |
| Phase 2 | 白猪系统（概览/搜索/积分）、Agents |
| Phase 3 | Cron 管理、记忆统计、技能目录（101项）、系统资源 |
| Phase 4 | 告警引擎、审计日志、SSE 心跳、刷新按钮 |
| User Fixes | 文档排序、技能弹窗预览、记忆状态中文标注、白猪状态映射、搜索修复、清除按钮修复 |

---

*本面板由 OpenClaw 系统自动部署，访问 `http://localhost:8001` 即可打开。*
