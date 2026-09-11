# 路由参数 description 补全报告（D2）

日期：2026-09-11  
范围：`services/fin_data/routes/`（不含 `composite_routes/`、`aspd_routes/`、metals/silver/myfund）  
原则：只补空描述；已有描述一字不改；不确定不编造。

## 1. 补前 / 补后统计

`scripts/count_route_param_descriptions.py`（AST；`description=DESC_*` 解析为常量文本）。

| 目录 | 参数总数 | 补前已填 | 补前空白 | 补后已填 | 补后空白 |
|------|----------|----------|----------|----------|----------|
| `routes/` | 984 | 393 | **591** | 935 | **49** |
| `composite_routes/`（未改） | 122 | 92 | 30 | 92 | 30 |
| `aspd_routes/`（未改） | 33 | 32 | 1 | 32 | 1 |
| `ts_code`（`routes/`） | 128 | 128 | 0 | 128 | 0 |

`routes/` 空白 **591 → 49**（−542）。机械项（limit / start_date / end_date / trade_date / fields）在 `routes/` **已清零**。

### 1.1 `routes/` 分文件

| 文件 | 补前空白 | 补后空白 |
|------|----------|----------|
| `tushare_fina_routes.py` | 62 | 0 |
| `tushare_stock_aux_routes.py` | 62 | 0 |
| `tushare_rate_routes.py` | 54 | 0 |
| `tushare_index_routes.py` | 50 | 0 |
| `tushare_futopt_routes.py` | 48 | 0 |
| `tushare_flow_routes.py` | 47 | 0 |
| `tushare_hk_routes.py` | 44 | 0 |
| `tushare_stock_routes.py` | 40 | 0 |
| `tushare_us_routes.py` | 36 | 0 |
| `tushare_cbbond_routes.py` | 34 | 0 |
| `tushare_fund_routes.py` | 25 | 0 |
| `paper_trade_routes.py` | 15 | 12 |
| `tushare_macro_routes.py` | 12 | 0 |
| `strategy_routes.py` | 10 | 9 |
| `finnhub_routes.py` | 8 | 8 |
| `cron_routes.py` | 7 | 5 |
| `jobs_routes.py` | 7 | 6 |
| `tushare_etf_routes.py` | 7 | 0 |
| `screen_badcase_routes.py` | 5 | 4 |
| `quality_routes.py` | 4 | 3 |
| `tushare_spot_fx_routes.py` | 4 | 0 |
| `xtick_routes.py` | 4 | 1 |
| `api_routes.py` | 2 | 0 |
| `flash_routes.py` | 2 | 0 |
| `realtime_routes.py` | 2 | 1 |

全部 `tushare_*.py` 空描述现为 **0**。

### 1.2 补前机械项 vs 实际补量

| 参数 | 补前空白 | 处理 |
|------|----------|------|
| `limit` | 172 | 全补，模板 `DESC_LIMIT` |
| `end_date` | 109 | 空白项全补日频模板；分钟线已有 datetime 描述，未改 |
| `start_date` | 108 | 同上 |
| `trade_date` | 64 | 全补 |
| `fields` | 19 | 全补 |
| 其余（period / ann_date / date / …） | 119 | 对照 Tushare 官方入参后补 70；余 49 未补 |

## 2. 模板与批次

集中定义：`routes/param_desc.py`。路由里只给**原先空白**的 `Query(...)` 加上 `description=DESC_*`，不复制散落字符串。

### 批次 A — 机械项（官方日频 / 分页口径）

| 常量 | 文本 |
|------|------|
| `DESC_START_DATE` | 起始日期（含），格式 YYYYMMDD |
| `DESC_END_DATE` | 结束日期（含），格式 YYYYMMDD |
| `DESC_TRADE_DATE` | 交易日，格式 YYYYMMDD |
| `DESC_LIMIT` | 返回条数上限 |
| `DESC_FIELDS` | 返回字段列表，逗号分隔 |

**不套日频模板**：`etf_min` / `hk_quote_mins` / `opt_mins` 的 `start_date`/`end_date`（已是 `YYYY-MM-DD HH:MM:SS` / datetime 字面量，保持原样）。

### 批次 B — Tushare 官方入参（逐接口对照 skill `tushare-finance/reference/接口文档`）

| 常量 | 官方语义来源（摘要） |
|------|----------------------|
| `DESC_ANN_DATE` | 公告日期 YYYYMMDD（利润表 / 限售解禁 / 可转债赎回 / 基金持仓等） |
| `DESC_F_ANN_DATE` | 实际公告日期（现金流量表） |
| `DESC_PERIOD` | 报告期=各季度最后一天，如 20171231 年报 |
| `DESC_COMP_TYPE` | 1一般工商业 2银行 3保险 4证券 |
| `DESC_REPORT_TYPE` | 1合并报表…6母公司等（利润表底部类型表） |
| `DESC_DATE` | 日期 YYYYMMDD（Shibor / Libor / LPR / 美债等利率接口） |
| `DESC_OFFSET` | 开始行数（`fund_manager` / `us_basic` / `us_daily_adj`） |
| `DESC_EXCHANGE` | 交易所代码（期货日线 / 仓单 / 持仓 / 结算 / 涨跌停） |
| `DESC_EXCHANGE_OPT` | SSE/SZSE/CFFEX/DCE/SHFE/CZCE（`opt_daily`） |
| `DESC_SYMBOL_FUT` | 合约或产品代码（`fut_holding`） |
| `DESC_START_M` / `DESC_END_M` | 开始/结束月份 YYYYMM（社融 / 货币供应 / PMI） |
| `DESC_START_Q` / `DESC_END_Q` | 开始/结束季度，如 2019Q1（`cn_gdp`） |
| `DESC_IND_NAME` | 指标名（美股资产负债表 / 现金流量表） |
| `DESC_HK_CODE` | 港交所代码，如 95009（`ccass_hold`） |
| `DESC_YEAR` | 年度（`fund_sales_vol`） |
| `DESC_START_WEEK` / `DESC_END_WEEK` | 开始/结束周期（`fut_weekly_detail`） |
| `DESC_L1/L2/L3_CODE` / `DESC_IS_NEW` | 中信行业成分 |

已有字面量**未替换**。例如 `fina_income` 的 `period="报告期 e.g. 20251231"`、`report_type="参考 Tushare 文档"`，以及 ETF / 现货黄金已写的「开始日期 YYYYMMDD」。

复现脚本：`scripts/backfill_route_param_descriptions.py`（幂等：已有非空 description 跳过）。

## 3. 未补清单（49）

全部在**非 Tushare 透传**的本地/第三方路由。无 Tushare 官方入参表可对照，按「不确定不补」留下。

### 3.1 本地运维分页 / 过滤（22）

| 文件 | 函数 | 参数 | 原因 |
|------|------|------|------|
| `cron_routes.py` | `_cron_task_logs` / `_cron_logs_list` | offset, status, task_id | 本地 cron 日志过滤，非 Tushare |
| `jobs_routes.py` | `jobs_list` / `jobs_logs` | status, type, scope, page, page_size, offset | 本地作业列表 |
| `paper_trade_routes.py` | positions/trades/runs | offset | 本地模拟盘分页 |
| `screen_badcase_routes.py` | `get_screen_badcases` | fail_code, from_dt, to_dt, offset | 管理端 badcase |
| `quality_routes.py` | `quality_results` / `quality_run` | scope, date | 本地质检；`date` 不是 Tushare 利率 `date` |

### 3.2 模拟盘业务参数（8）

`paper_trade_routes.py`：`strategy_name`×3、`status`、`pool_type`、`symbol`×2、`refresh`、`side`。语义来自本地模拟盘，不是 Tushare 入参。

### 3.3 Finnhub（8）

`finnhub_routes.py`：`symbol`×4、`category`、`count`、`freq`、`metric`。上游是 Finnhub，未用 Tushare 官方表填写。

### 3.4 策略观察池阈值（9）

`strategy_routes.py`：`top_popular`、`top_org`×2、`max_topics`、`stocks_per_topic`、`top_kline`、`top`、`max_flashes`、`max_stocks_per_topic`。本地策略参数。

### 3.5 其它本地（2）

| 文件 | 函数 | 参数 | 原因 |
|------|------|------|------|
| `realtime_routes.py` | `api_realtime_conditions` | add_index | 实时条件选股本地开关 |
| `xtick_routes.py` | `kline_market` | fq | XTick 复权标记，非 Tushare `fields`/`adj` |

范围外未动：`composite_routes` 30 条、`aspd_routes/mootdx.py` 的 `categories` 1 条。

## 4. 测试结果

环境：`services/fin_data/.venv/bin/pytest`

| 套件 | 结果 |
|------|------|
| `tests/test_route_param_descriptions.py`（新增契约） | 通过 |
| `tests/test_tushare_*.py`（含 etf / spot_fx / fina / stock_aux / rate / index / futopt / flow / hk / stock / us / cbbond / fund / macro / extended / factor / client_pool / financial_backfill） | 通过 |
| `tests/test_route_hardening.py` | 通过 |

合计：**约 415 passed，0 failed**（分两批：334 + 87，后者含重复的 description 契约 6 条）。

新增契约要点：

- `tushare_*.py` 无空白 Query 描述
- `routes/` 机械五参数无空白
- 分钟线日期不是日频模板
- `fina_income` 原有字面量未被改写成常量
- count 工具能解析 `description=DESC_LIMIT`

`ruff check` + `ruff format --check`：新文件 `param_desc.py` / count / backfill / 契约测试通过。未对既有 `Optional[str]`（UP045）做全仓整改。

未重启服务；未 commit / push。

## 5. 文件清单

**新增**

- `routes/param_desc.py` — 统一模板
- `scripts/backfill_route_param_descriptions.py` — 只补空描述的 AST 写入
- `tests/test_route_param_descriptions.py` — 契约测试
- `docs/route_param_descriptions_backfill_report.md` — 本报告

**修改**

- `scripts/count_route_param_descriptions.py` — 解析 `DESC_*` 名/属性
- 24 个路由：`tushare_{fina,stock_aux,rate,index,futopt,flow,hk,stock,us,cbbond,fund,macro,etf,spot_fx}_routes.py`，以及 `api_routes.py` / `flash_routes.py` / `cron_routes.py` / `jobs_routes.py` / `paper_trade_routes.py` / `quality_routes.py` / `realtime_routes.py` / `screen_badcase_routes.py` / `strategy_routes.py` / `xtick_routes.py`（后一组仅补空白 `limit`）

**未改**

- `composite_routes/**`、`aspd_routes/**`、metals / silver / myfund
- 任何端点行为、参数名、默认值、校验、已有 description 字面量
