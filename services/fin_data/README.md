# fin-data · A股/港美股金融数据聚合与策略服务

fin-data 是一个面向 AI Agent 与 Web 工作台的金融数据聚合、存储查询、策略分析与模拟交易服务。它以 FastAPI 提供统一 REST API（默认端口 `:8000`），向上游采集多源行情/财务/资金/研报/情绪数据，向本机 Agent 技能、dashboard 前端与周边服务提供只读或受控的数据访问。

- 语言/框架：Python 3.11+ / FastAPI / uvicorn
- 数据库：MySQL（阿里云 RDS，生产）或 SQLite（开发回退），经 `core/db_connection.py` 双后端透明适配
- 定时任务：APScheduler（进程内，`cron/cron_store.py` 管理 `cron_tasks` 表）+ 系统 crontab（`cron/fin_data_crontab.txt`）
- 部署：`deploy.sh`（前台 PID / systemd 双模式）

**XTick 已退役（2026-09-04）**：8 个采集任务全部 `enabled=0`，采集代码硬停并有运行时 guard；不会再补采或回填。`market_minute_kline`（9 月 4 日部分）、`market_amount_stat`（截至 9 月 4 日）、`fundamental_*`（各表最后公开日为 8 月 21–22 日）等旧数据仅作历史快照，API 返回 `data_as_of` / `stale` / 停采说明。`/api/v1/xtick/*` 路由为兼容保留；第三方实时读穿失败时返回结构化 503，不再作为内部兜底或推荐数据源。日线消费方已切 `market_daily_kline`，分钟线无替代源时明确降级。

## 1. 架构定位

fin-data 是 `ai-agent-platform` 生态下的**核心数据服务**，位于数据层与 Agent/前端之间。

| 周边服务 | 关系 |
|---------|------|
| **dashboard**（AI 工作台前端，`:8001`） | fin-data 前端已并入 dashboard，经 `/api/findata/*` 反向代理回本服务 `:8000`；fin-data 自身只保留极简 `/` 状态页与 `/docs` |
| **resonance**（国家队宽基 ETF 五灯共振，`:8002`） | fin-data 通过 composite 层（`/api/v1/composite/market-strategy`、`/api/v1/composite/fund-dossier`）**只读集成**其信号 |
| **ifund**（基金数据，`:8003`） | fin-data 的 onepage（`onepage/ifund_holdings.py`）**只读集成**其持仓/净值数据 |
| **ai-agent-platform** | 父 monorepo；`agents/`、`lib/`、`skills/`、`PROJECTS/` 策略工具层的物理真源位于该仓库内 |

fin-data 对 resonance / ifund 均为**只读集成**，不反向写数据。

开盘啦特色数据采用匿名只读采集，提供标签配置、板块排序、竞价过程、龙虎榜，
以及低 PE、高股息、破净、百日新高等特色标签股票池与按响应表头对齐的研究指标。
`GET /api/v1/kaipanla/monitor` 返回可供机器人轮询的采集健康度与稳定状态标识，
不触发上游请求。接口、采集范围与部署说明见 [kaipanla/README.md](kaipanla/README.md)。
该批记录按采集存储时间设置 7 天窗口，每天北京时间 03:20 由 `kaipanla_cleanup` 限批清理，
严格小于截止时间才到期；预算积压后续续清，引用中的证据临时保护。24 小时 TTL 仅标记数据陈旧。
可先运行 `python scripts/cleanup_kaipanla.py` 预览，
加 `--apply` 才删除。删除空间先供数据库复用，周日满足条件时另尝试文件空间回收，结果在 `space` 中说明。

股票研究数据包为 Bot 提供按需取数的公共事实入口，独立于 OnePage 的整页组装与 AI 解读：

| GET API | 用途 |
| --- | --- |
| `/api/v1/composite/product-analysis?query=600570&focus=overview` | 主档解析身份后，按研究目的获取模块；`focus` 支持 `overview/fundamental/trading/risk`，可选 `market/exchange` 消歧 |
| `/api/v1/composite/product-analysis/section?snapshot_id=…&section=fundamentals&offset=0&limit=10` | 从精确版本快照取模块明细；尚未加载的模块按需加载并派生新快照 ID |
| `/api/v1/composite/product-analysis/monitor` | 缓存命中、缺项、模块异常、响应大小、平均耗时和存储量；不触发市场数据采集或模型调用 |

本期支持股票身份（沪深京、港股、美股），基金和黄金明确返回不支持。A 股提供行情、财务、估值、公告、持有人、技术指标和特色观察模块；港美股先支持行情、财务比率和估值，其他模块返回 `unsupported`。产品身份来自主档；同名歧义返回候选，不猜市场。各模块及指标保留自己的 `as_of/period/unit/currency/status/missing/limitations`，快照 ID 不表示所有模块来自同一时点。无数据不填零，过期模块不伪装新数据。特色模块只读已采集缓存，只输出身份、日期、单位和语义均已核验的部分事实，并保留整体覆盖不完整提示。

公共缓存默认位于 `data/product_analysis.sqlite`，可用 `PRODUCT_ANALYSIS_CACHE_PATH` 指向持久化可写目录；同一实例多 worker 需要共享此文件，跨主机副本不自动共享。公开事实跨用户与 Bot 复用，不存用户偏好、私有持仓、聊天内容或模型报告。模块 TTL 独立：报价与估值 15 秒、财务与持有人 6 小时、公告/技术/特色 5 分钟；部分结果最多 60 秒且不超过模块原 TTL，异常 30 秒。慢变盈利预测独立缓存 6 小时，失败或空页 30 秒，避免随行情刷新重复抓取；缓存写入时间不替代预测观察时间。并发请求通过请求内复用与 SQLite 短租合并。写入及 monitor 请求触发 7 日清理；模块、快照、慢变资源各最多 3,000 行，合计事实内容最多 64 MiB，SQLite 页与 WAL 另有空间开销。容量淘汰或到期的快照返回 404，需重新取包；读取旧版本只标记过期，不静默替换其指标。明细按 `metrics` 在前、`items` 在后的连续序列分页。

MyFund 的 `product_analysis` 与 `product_analysis_section` 是对应的两个专用只读工具，普通 Bot 与股票研究自动化均可发现。自动化仍校验数据类别开关和既有 Bot 授权。工具默认最多输出 4,000 字符的合法 JSON，优先保留语义、单位、时点和缺项，再分配各模块的指标预算，未展示内容提供续查入口；无法容纳单行时明确报错，不循环翻页。数据层不额外调用 LLM，最终报告由 Bot 生成。监控的 `state_token` 是状态/模块类别/容量满状态的健康指纹，正常流量导致的累计计数增长不会改变它。`usage.internal_http_requests` 统计内部 HTTP，不等同于实际外部供应商请求；`model_tokens` 未测量，不用字符数估算 token 或费用。

可在部署机器执行以下验收命令（从仓库根目录运行，使用服务现有的认证环境或 `FIN_DATA_TOKEN_FILE`）：

```bash
# 路由预检，不获取产品模块；缺服务、鉴权失败、路由未部署会分别记录。
python services/fin_data/scripts/validate_product_analysis.py \
  --base-url http://127.0.0.1:8000 --preflight-only --after-seconds 16 \
  --output /tmp/product-analysis-preflight.json

# 五标的首次/重复/16秒后查询，保存响应、模块缺口、缓存和调用量。
python services/fin_data/scripts/validate_product_analysis.py \
  --base-url http://127.0.0.1:8000 --after-seconds 16 \
  --output /tmp/product-analysis-data.json

# Bot 配置检查，默认不调用模型；配置现有模型凭证后加 --run 才执行。
python services/myfund/scripts/validate_product_analysis_bot.py \
  --fin-data-base-url http://127.0.0.1:8000 \
  --output /tmp/product-analysis-bot.json
```

数据验收覆盖 `600570/002155/600036/00700.HK/AAPL`；`cold/warm` 是观察次序，不会清服务缓存，实际命中看 `cache/usage`。报告区分真实 HTTP、预检、模拟与未测，HTTP 200 的部分数据不会标成完整研究。Bot 验收仅开放两个注册的只读工具，默认三种问题、最多四轮工具调用；可用 `--case` 单独选样本。模型凭证显式通过 `--api-key-env`（默认 `DEEPSEEK_API_KEY`）或 `--model-db` 指定的只读 SQLite 模型配置提供，不自动连接用户 MySQL、不启动生产 Agent 任务。只有供应商实际返回的 usage 才计入 token，缺失值保持未知。财务和估值各来源有独立超时，可选来源失败保留已返回事实；中断的慢变预测短缓存 30 秒，避免随 15 秒估值刷新重复抓取。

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
├── product_analysis/       # 按模块规划的股票研究事实包 / 精确快照 / 有界共享缓存 / 监控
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
vi .env          # 填写 FIN_DATA_ADMIN_PASSWORD / JIN10_MCP_TOKEN 等（非 DB 键）
# 生产 DB 凭据不在 .env：在 /etc/fin-data-prod.env（root-only，systemd 注入）。
# 本地开发可用 SQLite（DB_TYPE=sqlite）或本机测试库，见 docs/DEPLOY.md §2.3。

# 4. 初始化数据库
.venv/bin/python3 -c "from core.db import init_db; init_db()"

# 5. 启动服务（默认仅供本机 Dashboard 反代）
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

启动后：

- 健康检查：`http://localhost:8000/health`
- API 文档：`http://localhost:8000/docs`
- 根状态页：`http://localhost:8000/`

独立对外提供 API 时必须放在 HTTPS/TLS 代理后；只有完成该配置后才显式
使用 `FIN_DATA_HOST=0.0.0.0`。生产浏览器入口统一使用 Dashboard。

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

**XTick 系列（2026-08-23 注册，2026-09-04 全部停用）**：

| id | source_id | 调度 | 状态 |
|----|-----------|------|------|
| 43 | `xtick_news` | `*/10 9-15 * * 0-4`（历史配置） | 停用 |
| 44 | `xtick_limitboard` | `*/5 9-11,13-14 * * 0-4`（历史配置） | 停用 |
| 45 | `xtick_emotion` | `*/5 9-11,13-14 * * 0-4`（历史配置） | 停用 |
| 46 | `xtick_auction` | `26 9 * * 0-4`（历史配置） | 停用 |
| 47 | `xtick_minute1m` | `40 15 * * 0-4`（历史配置） | 停用 |
| 48 | `xtick_moneyflow` | `40 15 * * 0-4`（历史配置） | 停用 |
| 49 | `xtick_amount` | `40 15 * * 0-4`（历史配置） | 停用 |
| 50 | `xtick_fundamental` | `0 9 * * 0`（历史配置） | 停用 |

> 备注：代码默认值、生产库和 guard 三层均为停用；不得通过 PATCH 或手工脚本恢复采集。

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
| `xtick` | 已退役；仅保留历史表与兼容查询路由 | MySQL/SQLite 历史快照 |

数据源客户端（`clients/`）另含：Tushare（`tushare_handler.py` / `tushare_client_pool.py`）、Yahoo/Google 网页行情（`web_quote_yf.py` / `web_quote_google.py` / `yahoo_finance_client.py`）、宏观与海外（`fred_client.py` / `cboe_pcr_client.py` / `spy_holdings_client.py`）、金十（`jin10_handler.py`）、ASPD A股直连（`aspd_em_client.py` / `aspd_ths_client.py` / `aspd_cninfo_client.py` 等）。`xtick_client.py` 仅为未删除的兼容实现，不列入可用数据源。

#### XTick 退役兼容面（2026-08-23 接入，2026-09-04 停采）

- **采集**：`crawl/crawl_xtick.py` 已硬停，8 个 `cron_tasks` 均为 `enabled=0`，不允许手工补跑。
- **历史表**：`market_minute_kline` / `market_amount_stat` / `fundamental_*` 等保留，不删除；读响应显式标注停采日期与数据截至日。
- **兼容路由**：`/api/v1/xtick/kline-1m|amount|fundamental` 只读旧数据；`kline-local` 实际读取持续维护的 `market_daily_kline`。`deep|quote|minute-rt|kline-market|history|indicator` 仍可能直连第三方，但不作为内部依赖；失败快速返回结构化 503。
- **替代/降级**：A 股、港股与 ETF 日线/52 周高低使用 `market_daily_kline`；实时价使用 `/api/v1/realtime/quotes`；分钟 K 暂无非 XTick 替代源，返回 `available=false`。

### 5.1.1 产品主数据

权威表是 `core_instruments`。只读入口是 `GET /api/v1/instruments` 与 `GET /api/v1/instruments/{market}/{code}`。列表默认排除 `governance_flag=quarantine`，不默认 `active`（美股缺 venue 时多为 `unclassified`）。`active_only=true` 或 `governance_flag=active` 才只看 active；`include_quarantine=true` 或 `governance_flag=quarantine` 才把隔离行算进来。卫星字段按代码 LEFT JOIN `etf_basic` / `hk_basic` / `us_basic` / `hk_etf_basic` / `hk_index_basic`，没有则空，不用名称推断类型。

现行任务、cron 和生产开关以 [`docs/runbooks/product-master.md`](docs/runbooks/product-master.md) 为准。2026-10-01 验收后，`event_us_basic`、`event_us_etf`、`event_hk_etf_index` 在生产是 `active + enabled=1`。新库 seed 仍插入 `registered + enabled=0`，重启不覆盖已经打开的行。核对 SQL 和重载方式写在那一页，不要按旧文把这三条再关回去。

A 股股票日更是内置 `a_stock_basic`（工作日 16:10，使用 `--refresh-statuses` 真实拉取 L/D/P，不降级 core-only），镜像 `a_stock_basic`。A 股 ETF 仍走内置 `etf_daily`：`etf_basic` 是卫星表，刷新后把沪深京 ETF 身份 upsert 进主表，不把跟踪指数折进去。港股股票走内置 `hk_basic`（每天 16:20）。`event_a_stock_basic`、`event_etf`、`event_hk_basic` 保持关闭，避免和内置任务双跑。

港股 ETF 读港交所 List of Securities（`crawl/crawl_hk_etf_index.py --hkex-list`），镜像 `hk_etf_basic`。`Exchange Traded Funds` 与 `Leveraged and Inverse` 都是 `etf`。美股 ETF 是另一张镜像 `us_etf_basic`，不并进 `us_basic`。只读接口不 JOIN `us_etf_basic`。

### 5.2 API 端点分类

| 类别 | 路径前缀 | 说明 |
|------|---------|------|
| 产品主档 | `/api/v1/instruments` | `core_instruments` 只读列表与详情；默认排除 quarantine |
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
| 行情兼容 | `/api/v1/xtick/*` | 已退役数据的历史查询与第三方读穿兼容；不是推荐数据源 |
| 综述 | `/api/v1/composite/*` | dossier 家族：stock/fund/hk/us/market/industry/gold/commodity 等 |
| 综述 | XTick 善后（2026-09） | `shareholders` / `breadth` 仅返回带 `data_as_of`、`stale=true` 的历史快照；港股 `quote_5d` 改读本地 `market_daily_kline` |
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

- `.env` **不入库**（`.gitignore` 已排除），在用 API 键（`FIN_DATA_ADMIN_PASSWORD`、`JIN10_MCP_TOKEN` 等）只从环境变量读取；退役的 `XTICK_TOKEN` 不再是必需配置。
- **生产 DB 凭据**（`DB_*`）2026-09-01 起已移出 `.env`，在 `/etc/fin-data-prod.env`（chmod 600，root-only，systemd 注入）；服务账号 `findata@%` 最小权限（无 DROP/ALTER/TRUNCATE）。`core/db_config.py` import 期硬闸拦截裸跑连生产。详见 `docs/DEPLOY.md` §2.3 / §六、`docs/ARCHITECTURE.md` §2.4。
- `data/*.db`、`data/` 下缓存/归档、`logs/`、`reports/` 等运行时产物**不入库**。
- **Token 鉴权**：外网访问需 `X-Fin-Data-Token` / cookie / `?token=` 之一；本机 `localhost` 请求免 token。token 存于 `~/.fin-data/token`（可经 `FIN_DATA_TOKEN_FILE` 覆盖）。
- **管理密码**：定时任务与模拟交易写操作统一由 `FIN_DATA_ADMIN_PASSWORD` 保护（`X-Admin-Password` 头），未设置时相关写端点返回 **503**。
- **CORS**：默认空白名单；通过 `FIN_DATA_CORS_ORIGINS` 显式开启，拒绝 `*`。
- 所有第三方凭证仅从 env 读取，不落盘、不入 git。
- **SEC User-Agent**：`us_sparse_fina` 的 SEC companyfacts 回退读取 `SEC_USER_AGENT`（应用名 + 可联系邮箱，见 `.env.example`）。未配置时该路径报错并记 `error`，不用占位邮箱发请求，也不把失败写成空结果。yfinance 能取到年报时不需要这个变量。真实邮箱只放运行环境的 `.env` / `/etc/fin-data-prod.env`。

## 9. 常见问题（简）

| 症状 | 排查 |
|------|------|
| `/health` 返回 503 | 看响应 `errors` 字段，定位 db / industry_leaders / scheduler 组件 |
| 定时任务写操作 503「未配置管理密码」 | `.env` 填 `FIN_DATA_ADMIN_PASSWORD` 后重启 |
| 美股稀疏财务 SEC 日更失败，或接口 503 提示 `SEC_USER_AGENT` | 在 `.env` 设置 `SEC_USER_AGENT`（应用名 + 联系邮箱）后重跑 `crawl_detail_gap_refresh.py --job us`。yfinance 已有年报时不会走 SEC |
| `database is locked` | SQLite 并发写冲突：迁 MySQL，或确认 WAL 已启用 |
| Tushare 接口 403「频率超限」 | 降频或改用 `/api/v1/web/quote` 兜底 |
| 金十列表空 | 检查 `JIN10_MCP_TOKEN`（不要带 `Bearer ` 前缀） |
| MySQL 建索引 1071 key too long | 已用 `(191)` 前缀索引；若重复数据阻断 UNIQUE 重建，跑 `scripts/fix_yp_topic_dups.py --apply` |
| 龙头池为空 | `python3 -m industry_leaders.cli leader-list`，必要时执行 seed-pack 初始化 |

---

如需查看更细的架构/部署/数据库说明，见仓库内 `docs/ARCHITECTURE.md`、`docs/DEPLOY.md`、`docs/DATABASE.md`。产品主数据的任务和开关见 `docs/runbooks/product-master.md`。
