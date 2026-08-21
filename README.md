# AI 金融工作台（ai-agent-platform）

金融数据服务 + 智能体 + 看板的单体仓库（monorepo）。

## 目录结构

| 目录 | 说明 |
|---|---|
| `services/fin_data` | 金融数据服务（核心）：行情 / 基本面 / 资金流 / 情绪 / 快讯 / 题材 / 选股池等 HTTP API 与数据采集、调度、质检 |
| `services/aoth-jobs` | 白猪账号运营相关定时任务 |
| `apps/dashboard` | Web 看板（前端静态资源 + 测试） |
| `agents/gold-intraday` | 黄金盘中（短线）智能体 |
| `agents/gold-tracker` | 黄金趋势评分智能体 |
| `agents/stock-tracker` | 选股 / 反转池智能体 |
| `agents/portfolio-tracker` | 组合跟踪智能体（cz 策略持仓查询等） |
| `agents/_template` | 智能体模板 |
| `lib` | 公共库（数据库配置、邮件发送、金价解析等） |
| `skills` | agim skills |
| `PROJECTS` | 项目档案 |
| `verify_unified.py` | 统一校验脚本 |

## 核心服务 fin-data

- 技术栈：FastAPI / uvicorn；systemd 服务 `fin-data.service`，默认监听 `127.0.0.1:8000`。
- 数据库：阿里云 RDS MySQL，连接配置见 `services/fin_data/.env`（`DB_NAME=fin-data`）。当前为**单库模型**：fin-data 为唯一业务库（88 张表），按前缀区分数据域：`core_`（基础/交易日历）、`market_`（行情/K 线/因子）、`fundamental_`（财务/一致预期/F10）、`flow_`（资金流/情绪/选股池/题材）、`text_`（公告/研报/快讯/观点）、`ops_`（任务/质量）。
- 主要能力（HTTP `/api/v1/*`）：A 股/港股/美股行情与 K 线、指数、基本面与 F10、资金流向、龙虎榜、两融、沪深港通、快讯（ths_flash）、题材（yp_topic）、选股池（xuangubao_pool）、情绪分析、红 K 榜、可转债、基金、策略模拟盘等；另有盈米 MCP 工具代理（`/api/v1/qieman/*`）。
- 数据链路：`crawl/`（ASPD / Tushare / 东方财富 / 同花顺等采集）→ 写入 fin-data；`cron/`（APScheduler + `cron_tasks` 表调度）；`jobs/`（任务/回填）；`quality/`（数据质量巡检）；`data_mirror/`（每日镜像）。
- 文档：`docs/ARCHITECTURE.md`（架构）、`docs/DATA_DICTIONARY.md`（数据字典）、`docs/db_ref_map.md`（代码-表引用地图）、`reports/`（迁移与清理报告）。

## 运行与部署

- 服务：`systemctl restart fin-data`（部署脚本 `services/fin_data/deploy.sh`）。
- Python 依赖：`services/fin_data/requirements.txt`。
- 环境变量：见 `services/fin_data/.env.example`（数据库连接、各数据源 key 等）。

## 智能体（agents）

每个 agent 为独立目录，含 `data/`（运行时数据，不入库）、`reports/`（日报）、`scripts/`（脚本）。示例：`cz_strategy_lookup.py`（组合策略持仓查询，读 fin-data 的 `cz_strategy_*` 表）。

## 约定

- 运行时数据 / 日志 / 备份不入库（见 `.gitignore`）。
- 数据库表变更遵循单库 + 前缀命名规范，详见 `services/fin_data/docs/ARCHITECTURE.md`。
