# fin-data · A股/港美股金融数据聚合与策略服务

fin-data 是一个面向 AI Agent 与 Web 工作台的金融数据聚合、存储查询、策略分析与模拟交易服务。它以 FastAPI 提供统一 REST API（默认端口 `:8000`），向上游采集多源行情/财务/资金/研报/情绪数据，向本机 Agent 技能、dashboard 前端与周边服务提供只读或受控的数据访问。

- 语言/框架：Python 3.11+ / FastAPI / uvicorn
- 数据库：MySQL（阿里云 RDS，生产）或 SQLite（开发回退），经 `core/db_connection.py` 双后端透明适配
- 定时任务：APScheduler（进程内，`cron/cron_store.py` 管理 `cron_tasks` 表）+ 系统 crontab（`cron/fin_data_crontab.txt`）
- 部署：`deploy.sh`（前台 PID / systemd 双模式）

**XTick 补充数据源（2026-08 接入，白银档）**：在 Tushare/腾讯/ASPD 之外引入 XTick 行情源，补齐分钟级与股东/股本数据。能力边界如实标注：白银档**无 `hot/*`（新闻/涨跌停/情绪/资金流/竞价）与 `core` 分笔权限**，可用「行情 + 盯盘 + 财务」组。已接入：1m 分钟K 落库（`market_minute_kline`，约 141.8 万行）、五档实时读穿（`/api/v1/xtick/deep`，不落库）、成交统计（`market_amount_stat`）、股东数+十大股东+十大流通+股本 4 表（周度增量）、9 个 `/api/v1/xtick/*` 端点、50+ 服务端计算指标。详见 §5.1 / §5.2。

## 1. 架构定位

fin-data 是 `ai-agent-platform` 生态下的**核心数据服务**，位于数据层与 Agent/前端之间。

| 周边服务 | 关系 |
|---------|------|
| **dashboard**（AI 工作台前端，`:8001`） | fin-data 前端已并入 dashboard，经 `/api/findata/*` 反向代理回本服务 `:8000`；fin-data 自身只保留极简 `/` 状态页与 `/docs` |
| **resonance**（国家队宽基 ETF 五灯共振，`:8002`） | fin-data 通过 composite 层（`/api/v1/composite/market-strategy`、`/api/v1/composite/fund-dossier`）**只读集成**其信号 |
| **ifund**（基金数据，`:8003`） | fin-data 的 onepage（`onepage/ifund_holdings.py`）**只读集成**其持仓/净值数据 |
| **ai-agent-platform** | 父 monorepo；`agents/`、`lib/`、`skills/`、`PROJECTS/` 策略工具层的物理真源位于该仓库内 |

fin-data 对 resonance / ifund 均为**只读集成**，不反向写数据。

## 2. 目录结构

```
fin-data/
├── app/                    # 入口：main.py（FastAPI 应用组装 + 启动/关闭生命周期）
├── core/                   # 基础设施：db / db_connection / db_config / _error_utils / _runtime_state / ttl_lru / agent_memory
├── clients/                # 数据源客户端：tushare / yahoo / google / fred / cboe / spy / jin10 / aspd_*
├── routes/                 # API 路由：通用源 / 行情 / 财务 / 资金流 / 研报 / 情绪 / 策略 / 模拟交易 / cron 等
├── crawl/                  # 定时爬虫：同花快讯 / 题材 / 选股通 / 东财机构 / 情绪异动 / 人气 / 红K / 股吧
├── services/               # 服务层：realtime_* / paper_trade / topic_ranking
├── cron/                   # 定时任务：cron_store / scheduler / fin_data_crontab.txt
├── config/                 # 静态配置：条件选股 / 题材关键词 / 清理策略（*.json）
├── tools/                  # 运维工具：verify_all_skills / aspd 冒烟 / 条件选股 CLI
├── onepage/                # 个股投研 OnePage（五维评分 / 五卡 / 直连 LLM / 缓存）
├── composite_routes/       # 复合综述层：dossier 家族（stock/fund/hk/us/market/industry/gold 等）
├── sentiment/              # 五因子市场情绪分析
├── strategies/             # 策略算法 + redk 红K短波 + yahoo 预热 + health_probe
├── industry_leaders/       # 行业龙头池（schema/store/importer/backtest/routes/cli/seeds）
├── decision_model/         # 投资决策模型（评分器 / 集成模型）
├── data_mirror/            # 日线镜像层（mirror_* 表 + 盘后增量 cron）
├── us_backtest/            # 美股牛熊回测
├── aspd_routes/            # ASPD A股直连数据源（非 Tushare）：东财/同花顺/巨潮/mootdx
├── migrations/             # SQL 迁移（MySQL DDL）
├── tests/                  # pytest 测试
├── docs/                   # 架构 / 部署 / DB / Tushare 集成等文档
├── scripts/                # 辅助脚本：迁移 / 回填 / 去重 / 同步
├── agents/                 # 策略工具层：gold-intraday / gold-tracker / portfolio-tracker / stock-tracker / _template
├── lib/                    # 共享库：database_config / email_sender / huangjinjiage_parser
├── skills/                 # 策略工具技能（如 fin-data-us-backtest）
├── PROJECTS/               # 策略专题研究文档
├── fin-data-resonance/     # SKILL.md stub（国家队 ETF 五灯共振，正文在 workspace/skills）
├── fin-data-industry-valuation/  # SKILL.md stub（申万行业估值，正文在 workspace/skills）
├── data/                   # 运行时产物（SQLite 库、缓存、归档，不入库）
├── deploy.sh               # 部署管理脚本
├── requirements.txt        # Python 依赖
└── .env.example            # 环境变量模板（复制为 .env 使用）
```

## 3. 快速启动

```bash
# 1. 克隆（fin-data 已并入 ai-agent-platform monorepo，原独立 fin-data.git 已废弃归档）
git clone https://github.com/benking007/ai-agent-platform.git
cd ai-agent-platform/services/fin_data

# 2. 创建虚拟环境并安装依赖
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 3. 配置环境变量
cp .env.example .env
vi .env          # 填写 FIN_DATA_ADMIN_PASSWORD / JIN10_MCP_TOKEN / XTICK_TOKEN 等（非 DB 键）
# 生产 DB 凭据不在 .env：在 /etc/fin-data-prod.env（root-only，systemd 注入）。
# 本地开发可用 SQLite（DB_TYPE=sqlite）或本机测试库，见 docs/DEPLOY.md §2.3。

# 4. 初始化数据库
.venv/bin/python3 -c "from core.db import init_db; init_db()"

# 5. 启动服务（端口默认 8000）
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

启动后：

- 健康检查：`http://localhost:8000/health`
- API 文档：`http://localhost:8000/docs`
- 根状态页：`http://localhost:8000/`

> 依赖安装也可用 `bash deploy.sh install`（自动建 venv、装依赖、初始化库）。

## 4. 部署与运维

### 4.1 deploy.sh

```bash
bash deploy.sh install          # 创建 venv + 装依赖 + 初始化数据库
bash deploy.sh init-db          # 仅初始化数据库
bash deploy.sh start            # 前台 PID 模式启动（nohup，日志 logs/uvicorn.log）
bash deploy.sh stop             # 停止
bash deploy.sh restart          # 重启
bash deploy.sh status           # 状态 + /health 检查
bash deploy.sh health           # 详细健康检查
bash deploy.sh logs             # tail -f 日志
bash deploy.sh systemd-install  # 安装为 systemd 守护服务
```

`deploy.sh` 启动 uvicorn 前会**手写解析** `.env`（不 `source`，避免 `;`/`=`/空格被 shell 误解释），并将敏感配置注入进程环境。

### 4.2 systemd

```bash
sudo bash deploy.sh systemd-install
sudo systemctl start fin-data
sudo systemctl status fin-data
sudo journalctl -u fin-data -f
```

单元文件生成于 `/etc/systemd/system/fin-data.service`，`ExecStart` 为 `uvicorn app.main:app`，
`EnvironmentFile=-.../.env` **+ `-/etc/fin-data-prod.env`**（后者覆盖 DB 键，2026-09-01 起），
`Restart=always`，`ExecStartPost` 执行 `scripts/wait_health.sh` 等待就绪。

### 4.3 定时任务（cron）

系统级 crontab 定义在 `cron/fin_data_crontab.txt`，覆盖数据采集、情绪分析、红K统计、健康探针、黄金 Agent、ifund 净值同步等。示例：

```
*/15 9-16 * * 1-5  ... python3 crawl/crawl_ths_flash.py ...   # 同花快讯
30 22 * * 1-5       ... python3 crawl/crawl_kline_stats.py ... # 红K统计（incremental 22:10 之后）
*/5  * * * *        ... python3 strategies/health_probe.py ... # 全量端点探针
```

进程内另有 APScheduler（`cron/cron_store.py` + `cron/scheduler.py`），通过 `/api/v1/cron/*` 管理动态任务（含 `data_mirror` 每日盘后增量、`industry_leaders` 每日归集等）。任务定义持久化于 `cron_tasks` 表。

**XTick 系列（2026-08-23 注册，id 43–50）**：

| id | source_id | 调度 | 状态 |
|----|-----------|------|------|
| 43 | `xtick_news` | `*/10 9-15 * * 0-4`（多源新闻） | 启用 |
| 44 | `xtick_limitboard` | `*/5 9-11,13-14 * * 0-4`（涨跌停/炸板） | 启用 |
| 45 | `xtick_emotion` | `*/5 9-11,13-14 * * 0-4`（打板情绪） | 停用（白银档无权限） |
| 46 | `xtick_auction` | `26 9 * * 0-4`（集合竞价） | 停用（白银档无权限） |
| 47 | `xtick_minute1m` | `40 15 * * 0-4`（1m K 落库） | **启用** |
| 48 | `xtick_moneyflow` | `40 15 * * 0-4`（个股资金流） | 停用（白银档无权限） |
| 49 | `xtick_amount` | `40 15 * * 0-4`（成交统计） | **启用** |
| 50 | `xtick_fundamental` | `0 9 * * 0`（股东数/十大股东/十大流通/股本，周度） | **启用** |

> 备注：45/46/48 因白银档无 `hot/*` 与 `core` 权限停用；47/49/50 为当前有效数据链路（1m K / 成交统计 / 股东股本周增量）。

### 4.4 日志位置

| 日志 | 路径 |
|------|------|
| 服务主日志 | `logs/uvicorn.log` |
| 各爬虫/探针日志 | `logs/<source>.log`（如 `ths_flash.log`、`kline_stats.log`、`health_probe.log`） |
| systemd 日志 | `journalctl -u fin-data` |

## 5. 主要能力

### 5.1 数据源清单

`clients/sources.py` 注册的通用数据源（`/api/v1/sources/{id}`）：

| source_id | 数据源 | 存储 |
|-----------|--------|------|
| `ths_flash` | 同花快讯 | SQLite/MySQL |
| `yp_topic` | 优品题材 | SQLite/MySQL |
| `xuangubao_pool` | 选股通全（涨跌池） | SQLite/MySQL |
| `eastmoney_org_trade` | 东财机构买卖 | SQLite/MySQL |
| `emo_mover_interpret` | 情绪异动解读 | SQLite/MySQL |
| `sentiment_popular` | 人气股 | SQLite/MySQL |
| `sentiment_analysis` | 五因子情绪分析缓存 | SQLite/MySQL |
| `kline_stats` | 红K线统计 | SQLite/MySQL |
| `industry_leaders` | 行业龙头股池 | SQLite/MySQL |
| `jin10` | 金十数据（MCP，实时） | 无持久化 |
| `tushare_finance` | Tushare 金融数据库 | 实时 API |
| `xtick` | XTick 补充源（白银档：1m K / 五档 / 成交统计 / 股东股本） | MySQL/SQLite |

数据源客户端（`clients/`）另含：Tushare（`tushare_handler.py` / `tushare_client_pool.py`）、Yahoo/Google 网页行情（`web_quote_yf.py` / `web_quote_google.py` / `yahoo_finance_client.py`）、宏观与海外（`fred_client.py` / `cboe_pcr_client.py` / `spy_holdings_client.py`）、金十（`jin10_handler.py`）、ASPD A股直连（`aspd_em_client.py` / `aspd_ths_client.py` / `aspd_cninfo_client.py` / `aspd_mootdx_client.py` 等）、**XTick**（`xtick_client.py`，token 取环境变量 `XTICK_TOKEN`）。

#### XTick 补充源（白银档，2026-08-23 接入）

- **定位**：Tushare 限频 / ASPD 无分钟级的补充源；采集入口 `crawl/crawl_xtick.py`，实时读穿端点 `routes/xtick_routes.py`（前缀 `/api/v1/xtick`，共 **9 个端点**）。
- **权限边界（如实标注）**：白银档**无** `hot/*`（新闻/涨跌停/情绪/资金流/竞价）与 `core` 分笔权限；可用「行情 + 盯盘 + 财务」组。因此 hot 系任务（news/limitboard/emotion/auction/moneyflow）在 `cron_tasks` 中**默认停用或降级**，核心启用的是 1m K / 成交统计 / 股东股本。
- **已落库表**：`market_minute_kline`（1m K，约 141.8 万行）、`market_amount_stat`（全市场成交额/涨跌家数）、`fundamental_shareholder_count` / `fundamental_top_holder` / `fundamental_top_flow_holder` / `fundamental_share_capital`（股东户数/十大股东/十大流通/股本 4 表，周度增量）。DDL 见 `migrations/20260823_xtick_*.sql`。
- **实时读穿（不落库）**：`/api/v1/xtick/deep` 五档盘口（5s TTL 缓存）、`/api/v1/xtick/quote`、`/minute-rt`、`/kline-market`、`/history`、`/indicator`（50+ 服务端计算指标，如 macd/rsi/ema/bbands/sma，参数透传）。
- **symbol 归一**：支持 `000001` / `600000.SH` / `hk00700` / `00700.HK` / `sh000001` 等常见写法；XTick type：1=A股 2=指数 3=港股 4=ETF 5=可转债。

### 5.2 API 端点分类

| 类别 | 路径前缀 | 说明 |
|------|---------|------|
| 通用数据源 | `/api/v1/sources/*` | 11 个注册源的 list/search/latest/dates |
| 行情 | `/api/v1/realtime/*` | 腾讯指数/个股实时行情、条件选股、贵金属、沪深港通 |
| 行情 | `/api/v1/web/quote` | Google/Yahoo Finance 兜底行情 |
| 行情 | `/api/v1/tushare/stock/*`、`/index/*` | Tushare A股/指数日线、基础信息 |
| 行情 | `/api/v1/kline`、`/api/v1/redk-short-wave` | 红K线统计、红K短波监控 |
| 财务 | `/api/v1/tushare/fina/*` | A股财务指标、三大报表、业绩预告 |
| 财务 | `/api/v1/tushare/fund/*`、`/etf/*`、`/us/*` | 公募基金、ETF、美股财务 |
| 资金流 | `/api/v1/tushare/flow/*` | 两融、大宗、龙虎榜、沪深港通 |
| 资金流 | `/api/v1/tushare/hk/*` | 港股行情、港股通（南向）成交 |
| 研报/资料 | ASPD（`/api/v1/...`） | 东财研报、F10、分钟资金流、巨潮公告、同花顺一致预期、全球资讯、mootdx 盘口 |
| 情绪 | `/api/v1/sentiment/*` | 五因子分析、操作建议、因子明细、报告 |
| 策略 | `/api/v1/strategies/*` | 机构共识、情绪强度、共振等 |
| 策略 | `/api/v1/industry-leaders/*` | 行业龙头池 CRUD、归集、回测、导出 |
| 决策 | `/api/v1/decision` | 投资决策模型 |
| 行情 | `/api/v1/xtick/*` | XTick 补充源：deep/quote/kline-1m/amount/fundamental/minute-rt/kline-market/history/indicator 9 端点 |
| 综述 | `/api/v1/composite/*` | dossier 家族：stock/fund/hk/us/market/industry/gold/commodity 等 |
| 综述 | 聚合层增强（2026-08） | `stock-dossier` 增 shareholders（股东户数/十大股东/十大流通/股本，读 `xtick/fundamental`）；`market-dossier` 增 breadth（全市场成交额/涨跌家数，读 `xtick/amount`）；`hk quote_5d` 增 XTick `kline-market` 兜底（Tushare `hk_daily` 限频时自动降级） |
| 综述 | `/api/v1/composite/onepage` | 个股投研 OnePage（五维评分 + 直连 LLM 解读） |
| 模拟交易 | `/api/v1/paper-trade/*` | 持仓、成交、快照、信号 |
| 回测 | `/api/v1/us-backtest/*` | 美股牛熊回测 |
| 定时任务 | `/api/v1/cron/*` | 任务 CRUD / 立即执行 / 日志（受管理密码保护） |
| 镜像 | `/api/v1/data-mirror/*` | 日线镜像层 stats / refresh |
| 健康 | `/health` | 启动状态与组件健康 |

完整端点见 `/docs`（Swagger UI）。

## 6. 策略工具层

策略工具层（`agents/` + `lib/` + `skills/` + `PROJECTS/`）是建立在 fin-data 数据之上的**长期跟踪 Agent 与专题研究**，物理真源位于 `ai-agent-platform` 仓库，通过 symlink 挂到各 CLI Agent 入口。

| Agent | 职责 | 消费 fin-data 的方式 |
|-------|------|---------------------|
| `gold-tracker` | 黄金基本面四模块加权评分（宏观/货币/情绪/技术），日报推钉群+邮件 | 读取 fin-data 提供的黄金相关行情与指标 |
| `gold-intraday` | 黄金日内择时（夜盘/午盘/晚盘窗口） | 调用实时行情端点 |
| `portfolio-tracker` | 中长期组合跟踪（核心+卫星+贵金属杠杆），早盘/收盘双轨简报 | 组合持仓 + 行情 + 触发位数据 |
| `stock-tracker` | 龙头选股 / 反转选股 / 模拟盘同步 | 行业龙头池 + 选股数据准备 |

- `lib/`：跨 Agent 共享库（数据库配置、邮件发送、黄金价格解析）。
- `skills/`：策略工具技能（如 `fin-data-us-backtest`）。
- `PROJECTS/`：策略专题研究文档（如美股温度数据源、Yahoo 反爬分析）。
- `_template/`：新建长期跟踪 Agent 的脚手架（`AGENT.md` / `context.md` / `MEMORY.md`）。

Agent 通过 HTTP 调用 fin-data 的 API（本机 `localhost:8000` 免 token），cron 由 `fin_data_crontab.txt` 统一调度。

## 7. 开发规范

- **绝对包导入**：统一使用 `from app.xxx` / `from core.xxx` / `from routes.xxx` / `from clients.xxx` 等绝对包路径，不写相对导入。
- **新路由放 `routes/`**：新增 API 端点写入 `routes/` 下对应功能域文件，并在 `app/main.py` 中 `include_router`。
- **新数据源**：在 `clients/sources.py` 注册（实现 `list_dates` / `list_by_date` / `search` / `get_latest` 等 handler），`/api/v1/sources/{id}` 自动生效。
- **测试放 `tests/`**：pytest，运行 `.venv/bin/pytest`。
- **爬虫独立**：每个 `crawl/crawl_*.py` 是独立脚本，可单独调试运行。
- **运行时产物不入库**：`data/` 下的库/缓存/归档、`logs/`、`reports/` 均被 `.gitignore` 排除。
- **文档**：架构/部署/DB 说明见 `docs/`，修改行为时同步更新。

## 8. 安全与排除

- `.env` **不入库**（`.gitignore` 已排除），API 键（`FIN_DATA_ADMIN_PASSWORD`、`JIN10_MCP_TOKEN`、`XTICK_TOKEN` 等）只从环境变量读取。
- **生产 DB 凭据**（`DB_*`）2026-09-01 起已移出 `.env`，在 `/etc/fin-data-prod.env`（chmod 600，root-only，systemd 注入）；服务账号 `findata@%` 最小权限（无 DROP/ALTER/TRUNCATE）。`core/db_config.py` import 期硬闸拦截裸跑连生产。详见 `docs/DEPLOY.md` §2.3 / §六、`docs/ARCHITECTURE.md` §2.4。
- `data/*.db`、`data/` 下缓存/归档、`logs/`、`reports/` 等运行时产物**不入库**。
- **Token 鉴权**：外网访问需 `X-Fin-Data-Token` / cookie / `?token=` 之一；本机 `localhost` 请求免 token。token 存于 `~/.fin-data/token`（可经 `FIN_DATA_TOKEN_FILE` 覆盖）。
- **管理密码**：定时任务与模拟交易写操作统一由 `FIN_DATA_ADMIN_PASSWORD` 保护（`X-Admin-Password` 头），未设置时相关写端点返回 **503**。
- **CORS**：默认空白名单；通过 `FIN_DATA_CORS_ORIGINS` 显式开启，拒绝 `*`。
- 所有第三方凭证仅从 env 读取，不落盘、不入 git。

## 9. 常见问题（简）

| 症状 | 排查 |
|------|------|
| `/health` 返回 503 | 看响应 `errors` 字段，定位 db / industry_leaders / scheduler 组件 |
| 定时任务写操作 503「未配置管理密码」 | `.env` 填 `FIN_DATA_ADMIN_PASSWORD` 后重启 |
| `database is locked` | SQLite 并发写冲突：迁 MySQL，或确认 WAL 已启用 |
| Tushare 接口 403「频率超限」 | 降频或改用 `/api/v1/web/quote` 兜底 |
| 金十列表空 | 检查 `JIN10_MCP_TOKEN`（不要带 `Bearer ` 前缀） |
| MySQL 建索引 1071 key too long | 已用 `(191)` 前缀索引；若重复数据阻断 UNIQUE 重建，跑 `scripts/fix_yp_topic_dups.py --apply` |
| 龙头池为空 | `python3 -m industry_leaders.cli leader-list`，必要时执行 seed-pack 初始化 |

---

如需查看更细的架构/部署/数据库说明，见仓库内 `docs/ARCHITECTURE.md`、`docs/DEPLOY.md`、`docs/DATABASE.md`。
