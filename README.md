# AI 金融工作台（ai-agent-platform）

AI 金融工作台 monorepo：统一承载**金融数据服务（fin-data）+ InvstBot 后端（自选、诊断与 Bot）+ 策略智能体（agents）+ Web 看板（dashboard）**，为 AI Agent 与投研工作流提供一站式数据聚合、存储查询与决策能力。

## 目录结构

| 目录 | 说明 |
|---|---|
| `services/fin_data` | 核心金融数据服务（FastAPI，默认 `:8000`）：行情 / 财务 / 资金流 / 情绪 / 快讯 / 题材 / 研报等 HTTP API 与数据采集、调度、质检；含聚合 dossier 综述 9 端点、A股 / 基金 / 宏观 / 贵金属 / 债券 / 美股市场看板、XTick 实时补充源 |
| `services/invstbot` | InvstBot 后端（FastAPI，`:8010`）：账号、Bot、自选、诊断与自动化、微投研、Agim harness。行情与档案经 fin-data 代理 |
| `services/myfund` | myfund 专属路由（ext CLI / SkillPay、盯盘宝、持仓、知识库）与商品技能；在 InvstBot 后端之上运行，待下线 |
| `apps/myfund-web` | myfund Web（Vite + React）。开发服务器 `:5173`，把 `/api` 代理到 `:8010` |
| `apps/myfund-desktop` | Mac / Windows 共享 Electron 壳，直接编译 myfund-web 业务源码；原 Linux 远端网站壳保留为 legacy 入口 |
| `services/aoth-jobs` | 白猪账号运营相关定时任务 |
| `apps/dashboard` | Web 看板（AI 工作台前端，`:8001`）：已并入 fin-data SPA、AI 金融分析师 chat、任务管理面板 |
| `agents/gold-intraday` | 黄金盘中（短线）智能体 |
| `agents/gold-tracker` | 黄金趋势评分智能体 |
| `agents/stock-tracker` | 选股 / 反转池智能体 |
| `agents/portfolio-tracker` | 组合跟踪智能体（cz 策略持仓查询等） |
| `agents/_template` | 智能体模板 |
| `lib` | 公共库（数据库配置、邮件发送、金价解析等） |
| `skills` | 独立 skills 仓库的引用（当前仅 `fin-data-us-backtest`） |
| `PROJECTS` | 项目档案 |
| `verify_unified.py` | 统一校验脚本 |

## 核心服务 fin-data

- 技术栈：FastAPI / uvicorn；systemd 服务 `fin-data.service`，默认监听 `127.0.0.1:8000`。
- 数据库：阿里云 RDS MySQL（开发可回退 SQLite）。**生产 DB 凭据不在 `.env`**：在 `/etc/fin-data-prod.env`（root-only，systemd 注入；服务账号 `findata@%` 最小权限），详见 `services/fin_data/docs/DEPLOY.md`。当前为**单库模型**：fin-data 为唯一业务库（**表数 90+**），按前缀区分数据域：
  - `core_`（基础 / 交易日历）、`market_`（行情 / K 线 / 因子）、`fundamental_`（财务 / 一致预期 / F10）、`flow_`（资金流 / 情绪 / 选股池 / 题材）、`text_`（公告 / 研报 / 快讯 / 观点）、`ops_`（任务 / 质量）。
- 主要能力（HTTP `/api/v1/*`）：见下方「核心能力清单」。
- 数据链路：`crawl/`（ASPD / Tushare / 东方财富 / 同花顺 / FRED / XTick 等采集）→ 写入 fin-data；`cron/`（APScheduler + `cron_tasks` 表调度，另有系统 crontab）；`jobs/`（任务 / 回填）；`quality/`（数据质量巡检）；`data_mirror/`（每日镜像）。
- 综述层：`composite_routes/` 提供 dossier 家族聚合端点（stock / market / industry / commodity / hk-stock / us-stock / fund + market-strategy + stock-signals 共 9 端点）与个股投研 OnePage。
- 看板层：A股市场看板、基金市场看板、宏观看板、贵金属看板、债券看板、美股市场看板 / 温度（各看板含多阶段 AI 化：智能日报、AI 选基、美林时钟、异动归因等）。
- 补充源：XTick 实时读穿（快讯 / 涨跌停 / 情绪 / 集合竞价 / 1 分钟线 / 资金流 / 成交额 / 基本面 8 类任务，`crawl/crawl_xtick.py`，默认停用、验证后启用）。

## 核心能力清单（按域）

| 域 | 能力 |
|---|---|
| **A股** | 行情 / K 线 / 复权、指数、财务指标 / 三大报表 / 业绩预告 / 分红解禁、F10、资金流向 / 龙虎榜 / 两融 / 沪深港通、涨跌停族 / 红K 线统计、筹码分布 / 集合竞价、行业估值分位、A股市场看板（宽度 / 指数估值 / 轮动地图 / 情绪周期 / 智能日报 / 涨停复盘） |
| **港股** | 行情 / 复权、财务指标与三大表、港股通（南向）成交、港股龙头（行业龙头池 listing=HK）。产品档案目标含港股 ETF 与指数，入库见 fin-data ADR 0001，本轮只定契约 |
| **美股** | 行情 / 财务、美股市场看板 / 温度、美股牛熊回测（us_backtest）。产品档案重建见 fin-data ADR 0002：`us_basic` 入库后，有真实交易所的行才标 active；任务启用前存量仍是 unclassified |
| **基金** | 基础信息 / 净值 / 持仓 / 销售保有、基金市场看板（公司 / 持仓 / 风格 / 经理 / 业绩榜 / ETF / 周报）、AI 选基（规则 NLU + 多因子打分 + 反馈闭环） |
| **商品 / 贵金属** | 伦敦金银、上金所现货（Au99.99 等）、贵金属看板（GLD/SLV 持仓 / DXY / CFTC 仓单 / 交叉比价 / 每日晨报） |
| **债券** | 中债 / 美债收益率曲线、信用利差、资金面 DR007 / Shibor / LPR、债券看板（宏观扩展 / 债汇联动 / 数据日历 / 晨报） |
| **宏观** | 中国（GDP / 社融 / M2 / PMI）+ 美国（FRED 采集）、宏观看板（财政 / 房地产 / 外部 / 金融条件 / 领先 5 模块、美林时钟定位、异动归因、每日简报） |
| **情绪** | 五因子市场情绪分析、快讯情绪打分与异动归因、人气股、情绪异动解读 |
| **策略** | 机构共识 / 情绪强度 / 多源共振观察池、行业龙头池（出入池闭环 / 回测）、投资决策模型、策略模拟盘（paper-trade）、红K 短波、外部策略桥接 |
| **XTick 实时读穿** | 8 类任务实时数据（快讯 / 涨跌停 / 情绪 / 集合竞价 / 1 分钟线 / 资金流 / 成交额 / 基本面），补充 Tushare 等源覆盖缺口 |

## 快速开始

```bash
# 1. 部署（建 venv + 装依赖 + 初始化数据库）
cd services/fin_data && bash deploy.sh install

# 2. 安装 systemd 服务并启动
sudo bash deploy.sh systemd-install
sudo systemctl start fin-data

# 3. 健康检查
curl http://127.0.0.1:8000/health

# 4. 常用运维
sudo systemctl restart fin-data     # 重启
sudo systemctl status fin-data      # 状态
bash deploy.sh logs                 # 日志
```

- API 文档（Swagger）：`http://127.0.0.1:8000/docs`；根状态页：`http://127.0.0.1:8000/`。
- Web 看板：`apps/dashboard`（`:8001`），经 `/api/findata/*` 反代回 fin-data `:8000`，并注入 `X-Fin-Data-Token`。
- 环境变量：`services/fin_data/.env.example`（数据库连接、各数据源 key、管理密码等）。
- Python 依赖：`services/fin_data/requirements.txt`。
- 鉴权：非本机调用必须带 `X-Fin-Data-Token`（或登录 cookie）。直连 `127.0.0.1` / `::1` 且**没有** `X-Forwarded-For`、`X-Real-IP`、`Forwarded` 时，默认可跳过 token，方便本机 cron。反代过来的客户端不能靠「TCP 对端是本机」绕过。若前面的反代会抹掉这些转发头，在 `.env` 设 `FIN_DATA_ALLOW_LOCALHOST_BYPASS=0`。`FIN_DATA_FORWARDED_ALLOW_IPS` 不要设成 `*`。

## myfund

后端在 `services/invstbot`（InvstBot），myfund 专属路由在 `services/myfund`（依赖 InvstBot，反之不行），浏览器在 `apps/myfund-web`，桌面壳在 `apps/myfund-desktop`。后端把行情、档案等请求转到 fin-data `:8000`。

| 部分 | 地址 | 说明 |
|---|---|---|
| `services/invstbot` | `:8010` | FastAPI（`invstbot-api`）。`8002` 被 resonance 占用，所以用 8010 |
| `services/myfund` | `:8010` | `myfund.service`：InvstBot 后端 + myfund 专属路由；与 `invstbot-api` 同库同端口，二选一 |
| `apps/myfund-web` | `http://localhost:5173` | 开发时 Vite 把 `/api` 转到 `http://localhost:8010`。可用 `VITE_API_BASE` 覆盖 |
| `apps/myfund-desktop` | 本机窗口 | 本地共享 UI，安全代理固定官方 API；Mac 原生回退版仍保留 |

### 关键环境变量

见 `services/invstbot/.env.example`。生产凭据在 `/etc/myfund-prod.env`（systemd 注入），不要写进仓库。

| 变量 | 说明 |
|---|---|
| `JWT_SECRET` | 登录令牌的 HMAC 密钥。生产用 `openssl rand -hex 32`。空字符串或 `.env.example` 里的示例值会拒绝启动。只在本机开发时设 `MYFUND_ALLOW_DEV_SECRET=1` |
| `MYFUND_KEY_ENC_KEY` | 落库密钥的口令（AES-256-GCM，前缀 `enc:v1:`），覆盖模型 `api_key` 和通知通道的 `authCode` / `appSecret` / `botToken` / `secret` / `clientSecret`。生产必填；未配置且没有 `MYFUND_ALLOW_DEV_SECRET=1` 时拒绝启动。换口令后旧密文解不开，需要在页面上重填，不要随便轮换 |
| 单进程 | 任务、熔断和缓存都在进程内存里。`WEB_CONCURRENCY`、`UVICORN_WORKERS` 或 `WORKERS` 大于 1 会拒绝启动。请用 `--workers 1`（不要开多 worker） |

### 启动

```bash
# 后端
cd services/invstbot
cp .env.example .env          # 填 JWT_SECRET；生产再填 MYFUND_KEY_ENC_KEY
bash deploy.sh install
bash deploy.sh start          # 0.0.0.0:8010，单进程

# Web
cd apps/myfund-web
npm install
npm run dev                   # http://localhost:5173

# 桌面（Mac / Windows 共享 UI；Linux 见该项目 README）
cd apps/myfund-desktop
npm run setup
npm test
npm run build
```

### 测试

后端用 `services/invstbot/run_tests.sh`（每个测试文件一个子进程，避免共享库和导入期环境变量打架）；`services/myfund/run_tests.sh` 复用它跑 myfund 专属路由的测试。默认打本机 MariaDB 库 `myfund_test_local`；连接写在 `.env` 的 `MYFUND_TEST_LOCAL_*`，已经导出的 `MYFUND_DB_*` 优先。

```bash
cd services/invstbot
./run_tests.sh                              # 全量
./run_tests.sh app/tests/test_notify.py     # 单文件
MYFUND_TEST_REMOTE=1 ./run_tests.sh         # 远程测试库，上线前再用
```

fin-data 不依赖数据库的鉴权 / 工具子集：

```bash
cd services/fin_data
python -m pytest tests/test_main_app_split.py tests/test_symbol_utils.py tests/test_db_sql_adaptation.py -q
```

对 `main` 的 pull request 会用 `./run_tests.sh` 跑 InvstBot 与 myfund 专属路由（GitHub Actions 里的 MariaDB）和 fin-data 子集，见 `.github/workflows/ci.yml`。工作流会跳过干净环境上已经失败、且与本次改动无关的少数模块（缺 pytest、需要完整 git 历史、依赖行情时段或文案基线）。本地有 MariaDB 时仍可直接 `./run_tests.sh` 跑全量。

## 文档导航（services/fin_data/docs）

| 文档 | 一句话说明 |
|---|---|
| `ARCHITECTURE.md` | 架构总览：服务定位、目录结构、数据流、单库模型与数据域划分 |
| `DATA_DICTIONARY.md` | 数据字典（唯一主字典）：全表清单与字段口径 |
| `DATABASE.md` | 数据库设计：库表演进、迁移与遗留说明 |
| `DB-API.md` | 数据库访问层：MySQL/SQLite 双后端适配与连接池 |
| `db_ref_map.md` | 代码-表引用地图（非字典） |
| `DEPLOY.md` | 部署与运维：deploy.sh / systemd / cron 调度 |
| `DEVELOPER-GUIDE.md` | 开发指南：规范、新增路由 / 数据源 / 测试 |
| `WEBUI.md` | Web 看板使用与页面说明 |
| `TUSHARE_INTEGRATION.md` | Tushare 集成：限频策略与备用源 |
| `STRATEGIES.md` | 策略层：机构共识 / 情绪强度 / 共振等观察池 |
| `KLINE_STATS.md` | 红K 线统计口径与链路 |
| `A_SHARE_PM.md` | A股市场看板专题（端点 / 口径 / 限制） |
| `FUND_PM.md` | 基金市场看板专题 |
| `GOLD_PM.md` | 贵金属数据专题（采集链路 / 端点 / 降级） |
| `BOND_PM.md` | 债券看板专题（库优先策略 / 已知限制） |
| `endpoint-param-cheatsheet.md` | 端点参数速查 |
| `tushare-skills-coverage.md` | Tushare skill 覆盖对照 |

## 智能体（agents）

每个 agent 为独立目录，含 `data/`（运行时数据，不入库）、`reports/`（日报）、`scripts/`（脚本），通过 HTTP 消费 fin-data `:8000`，由 crontab / APScheduler 统一调度。

| 智能体 | 一句话说明 |
|---|---|
| `gold-intraday` | 黄金积存金短线日内择时：夜盘 / 午盘 / 晚盘三时段监控 + 事件驱动告警层 |
| `gold-tracker` | 黄金基本面四模块加权评分（宏观 / 货币 / 情绪 / 技术），按日跟踪并推送日报 |
| `stock-tracker` | 龙头选股 / 反转选股 / 模拟盘同步，早报与回测日历动态对齐 |
| `portfolio-tracker` | 中长期组合跟踪（核心 + 卫星 + 贵金属杠杆），早盘 / 收盘双轨简报 |
| `_template` | 新智能体脚手架（AGENT.md / context.md / MEMORY.md） |

## 仓库约定

- **提交规范**：conventional commits（`feat` / `fix` / `docs` / `chore` / `refactor` / `perf` / `test` / `security` + 作用域），如 `feat(fin-data): ...`、`fix(dashboard): ...`。
- **单库 + 前缀命名**：全部业务表收敛在 fin-data 单库，按 `core_` / `market_` / `fundamental_` / `flow_` / `text_` / `ops_` 前缀区分数据域，新增表须遵循该规范（详见 `docs/ARCHITECTURE.md`）。
- **运行时数据不入库**：`.env`、`agents/*/data/`、`agents/*/reports/`、`logs/` 及敏感文件（持仓 / 仓位 / 密钥）均被 `.gitignore` 排除。已经进过版本库的用 `git rm --cached` 移出索引，工作区文件保留。
- **文档随改随更**：修改行为时同步更新 `docs/` 对应文档。
