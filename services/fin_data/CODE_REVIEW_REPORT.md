# fin-data 代码审查报告

**审查日期**: 2026-09-08
**审查范围**: `/workspace/services/fin_data` 全项目（416 个 Python 文件，约 155,818 行代码）
**项目版本**: ai-agent-platform monorepo 内 fin-data 服务

---

## 一、项目概述

fin-data 是一个面向 AI Agent 与 Web 工作台的金融数据聚合、存储查询、策略分析与模拟交易服务。基于 Python 3.11+ / FastAPI / uvicorn 构建，使用 MySQL（阿里云 RDS，生产）或 SQLite（开发回退）作为数据库后端。

**核心能力**：
- 多源金融数据采集（同花顺快讯、优品题材、东财机构、Tushare、Yahoo Finance、金十等 11+ 数据源）
- 统一 REST API（约 80+ 端点，覆盖行情、财务、资金流、研报、情绪、策略等）
- 定时任务调度（APScheduler + 系统 crontab）
- 个股投研 OnePage（五维评分 + AI 解读）
- 模拟交易、行业龙头池、美股回测等策略功能
- 复合综述层（dossier 家族：stock/fund/hk/us/market/industry/gold 等）

**目录结构**（核心模块）：
| 目录 | 文件数 | 职责 |
|------|--------|------|
| `app/` | 1 | 入口：FastAPI 应用组装 + 生命周期 |
| `core/` | 22 | 基础设施：DB连接池、配置、工具函数 |
| `routes/` | 36 | API 路由定义 |
| `jobs/` | 10 | 任务引擎：调度、执行、限频 |
| `crawl/` | 40 | 定时爬虫脚本 |
| `clients/` | ~15 | 数据源客户端封装 |
| `composite_routes/` | ~25 | 复合综述层 |
| `onepage/` | ~15 | 个股投研报告 |
| `services/` | ~10 | 服务层：实时行情、模拟交易等 |
| `tests/` | 67 | pytest 测试 |

---

## 二、审查发现

### 1. 代码质量与可维护性

#### 1.1 【高】`app/main.py` 过度膨胀（670 行）

**文件**: `app/main.py`

`main.py` 既是 CLI 入口、又是 FastAPI 应用组装、还内联了 Token 鉴权中间件、CORS 配置、全局异常处理、请求统计中间件、startup/shutdown 生命周期等。单文件承载了过多职责。

**具体问题**：
- 第 130-670 行全部在 `if HAS_FASTAPI:` 块内，约 540 行代码形成一个巨大的条件块
- Token 鉴权逻辑（第 212-314 行）内联在 main.py 中，约 100 行，应独立为 `core/auth.py`
- 路由注册占约 200 行（第 345-667 行），采用逐行 `app.include_router` 并穿插 try/except
- startup 事件处理函数（第 505-583 行）包含 7 个初始化步骤，80 行

**改进建议**：
- 将鉴权中间件抽取到 `core/auth.py`
- 将路由注册逻辑抽取到 `app/router_registry.py`，使用循环或配置驱动注册
- 将 startup/shutdown 逻辑抽取到 `app/lifecycle.py`

#### 1.2 【高】`jobs/handlers.py` 过长（1892 行）

**文件**: `jobs/handlers.py`

单个 handler 文件包含了所有任务执行体的实现逻辑，其中 `_run_kline_job` 函数（第 871-1270 行）就有约 400 行，嵌套层级深达 6-7 层。

**具体问题**：
- `_run_kline_job` 单函数 400 行，A 股/港股/美股处理逻辑全部内联
- `_a_day_batch`（第 731-869 行）约 140 行，重复的 failed 追踪和 cursor 保存模式
- `tushare_financial_backfill`（第 1347-1530 行）和 `tushare_adj_factor_backfill`（第 1546-1709 行）结构高度相似，存在大量重复
- 三个 `_*_cooperative_sleep` 函数（第 1318-1325, 1534-1541, 1711-1720 行）完全相同的模式

**改进建议**：
- 将 `_run_kline_job` 拆分为 `_run_a_share_kline`、`_run_overseas_kline` 等子函数
- 抽取公共的 cooperative_sleep 工厂函数
- 提取 cursor 管理和 failed 追踪逻辑为通用 mixin/helper

#### 1.3 【高】多个核心模块超过 1000 行

| 文件 | 行数 | 说明 |
|------|------|------|
| `core/a_share_market.py` | 5034 | A 股市场快照 |
| `composite_routes/us_temperature.py` | 4310 | 美股温度指数 |
| `core/fund_market.py` | 3548 | 基金市场 |
| `core/db.py` | 3097 | 数据库查询函数集 |
| `composite_routes/bond_market.py` | 2968 | 债券市场 |
| `sync/tushare_financial_backfill.py` | 2845 | 财务回填 |
| `onepage/cards.py` | 2178 | OnePage 卡片 |

这些文件都超过了合理的单文件规模（建议 500 行以内），应按功能拆分。

#### 1.4 【中】`core/db.py` 职责不清

**文件**: `core/db.py`（3097 行）

该文件本应是数据库基础层，但混入了大量业务查询函数（同花快讯 CRUD、优品题材 CRUD、选股通 CRUD、机构交易 CRUD 等），实际上是一个 "上帝模块"。

**改进建议**：
- `core/db.py` 应仅保留 `init_db`、`get_connection`、schema DDL 等基础设施
- 各数据源的 CRUD 操作应移到对应的 store 模块（如 `stores/ths_flash_store.py`）

#### 1.5 【中】`core/db_connection.py` 中 SQL 适配层复杂度高

**文件**: `core/db_connection.py`（1069 行）

`_adapt_sql` 函数（第 46-115 行）和 `adapt_schema` 函数（第 767-984 行）使用了大量正则表达式进行 SQLite ↔ MySQL 的 SQL 语法转换。这种方法虽然有效，但存在隐患：

- 正则无法覆盖所有 SQL 变体，边界情况可能导致 SQL 错误
- `_adapt_sql` 中的保留字处理（第 85-113 行）用循环 `re.sub` 处理约 15 个保留字，然后再用循环恢复被误转的 SQL 关键字（约 40 个），每次 SQL 执行都要跑这两轮正则
- 第 89-94 行中 `re.sub` 对 MySQL 保留字列名加反引号的正则不够精确，可能误匹配非列名位置

**改进建议**：
- 考虑使用 SQLAlchemy Core 或类似的 SQL 构建工具替代手写正则转换
- 至少为 `_adapt_sql` 和 `adapt_schema` 添加更完整的单元测试

#### 1.6 【低】命名不一致

- 函数前缀混用 `_` 下划线私有和公开：`cli_list` vs `_serialize_item` vs `api_source_dates`
- 变量命名不统一：`db_path` / `DB_SQLITE_PATH` / `temp_db` 在不同上下文混用
- 一些缩写不直观：`_f()` (float 转换)、`_ymd()` (日期转换)、`_rr` / `_hr` (Response 类)

---

### 2. 潜在 Bug 与错误处理

#### 2.1 【高】`jobs/handlers.py` 中 `_call_with_timeout` 线程泄漏

**文件**: `jobs/handlers.py` 第 537-554 行

```python
def _call_with_timeout(fn, timeout_s, *args):
    box = {}
    def _run():
        try:
            box["ok"] = fn(*args)
        except Exception as ex:
            box["err"] = ex
    t = threading.Thread(target=_run, name="fin-job-timeout", daemon=True)
    t.start()
    t.join(timeout_s)
    if t.is_alive():
        raise TimeoutError(...)
```

当超时发生时，工作线程继续在后台运行（daemon=True 只保证进程退出时不等它），但线程持有的资源（HTTP 连接、yfinance session 等）不会被释放。如果频繁超时，会造成线程积压。

**改进建议**：使用 `concurrent.futures.ThreadPoolExecutor` 配合 `future.cancel()` 或更细粒度的超时控制。

#### 2.2 【高】`_retryable` 使用中文字符串匹配判断异常类型

**文件**: `jobs/job_worker.py` 第 206-217 行

```python
def _retryable(ex):
    s = str(ex).lower()
    if "权限" in str(ex) or "参数" in str(ex) or "找不到" in str(ex):
        return False
    return (
        "频率超限" in str(ex) or "限频" in str(ex) or ...
    )
```

通过中文字符串匹配来判断异常是否可重试，非常脆弱。如果上游错误消息格式变化或编码问题，判断就会失效。且对 `ex` 调用了两次 `str(ex)` 而不是复用变量 `s`。

**改进建议**：定义专门的异常类层次结构（如 `RetryableError`、`PermanentError`），通过 `isinstance` 判断。

#### 2.3 【中】连接未在异常路径释放的风险

**文件**: `jobs/handlers.py` 第 199-227 行等

虽然大部分连接使用了 `try/finally` 模式，但 `_list_trade_dates`、`_max_kline_trade_date` 等函数中，如果 `conn.cursor()` 或 SQL 执行抛出异常，cursor 对象可能未关闭。在高并发场景下可能消耗连接池资源。

**文件**: `jobs/job_manager.py` 中 14 处 `conn.close()` 都在 `finally` 中，这是好的，但 `_conn()` 每次新建连接的模式在高频调用时效率不高。

#### 2.4 【中】`app/main.py` 中 SQLite WAL 设置的时序问题

**文件**: `app/main.py` 第 568-576 行

```python
# 4) SQLite WAL 模式
try:
    from core.db import get_connection
    with get_connection() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
```

当 `DB_TYPE=mysql` 时，`get_connection()` 返回的是 MySQL 连接，对其执行 `PRAGMA` 会失败（MySQL 不识别 PRAGMA）。虽然 catch 了异常只是 warning，但这说明代码没有区分数据库类型就执行 SQLite 特定操作。且此 WAL 设置在 `db_connection.py` 第 760-764 行已经在每次 SQLite 连接时设置了，这里是冗余操作。

#### 2.5 【中】`core/db_connection.py` 中 fork 后连接池状态重置

**文件**: `core/db_connection.py` 第 470-487 行

`_reset_after_fork_locked` 在 fork 后重置连接池状态，但只在 `checkout` 时检查（第 533 行）。如果子进程从未 checkout，旧连接的引用仍然存在于 `_all` 字典中。这在使用 multiprocessing 的场景下可能导致连接泄漏。

#### 2.6 【低】`onepage/interpret.py` 数字校验可能误拦

**文件**: `onepage/interpret.py`

AI 解读模块对 LLM 返回的文本做数字溯源校验（确保引用的数字来自源数据），但正则匹配可能在边界情况下误拦合理的文本（如 "2026年" 被当作数字引用校验）。

---

### 3. 安全性

#### 3.1 【高】硬编码的东财 UT_TOKEN

**文件**:
- `services/realtime_sge_em.py` 第 35 行: `UT_TOKEN = "fa5fd1943c7b386f172d6893dbfba10b"`
- `services/realtime_hsgt_em.py` 第 31 行: `UT_TOKEN = "fa5fd1943c7b386f172d6893dbfba10b"`

虽然这是东方财富公开接口的通用 token（非私密凭证），但硬编码在源代码中违反了安全最佳实践。如果 token 被更换，需要修改代码并重新部署。

**改进建议**：移到环境变量或配置文件中，如 `EM_UT_TOKEN = os.getenv("EM_UT_TOKEN", "fa5fd1943c7b386f172d6893dbfba10b")`。

#### 3.2 【高】`cron/cron_store.py` subprocess 命令注入风险（已缓解但不完全）

**文件**: `cron/cron_store.py` 第 27-67 行, 第 809 行

`SOURCE_COMMANDS` 是硬编码的命令映射表，`run_task_impl` 通过 `source_id` 查找命令并用 `subprocess.run(cmd, ...)` 执行。虽然命令参数是预定义的列表（非 shell=True），但如果未来有人扩展 `SOURCE_COMMANDS` 时引入用户输入，就可能产生命令注入。

**缓解措施**：当前实现确实使用了列表参数（`shell=False`），这是安全的。但应在代码注释中明确标注安全约束。

#### 3.3 【中】Token Cookie 安全属性不完整

**文件**: `app/main.py` 第 306-311 行

```python
resp.set_cookie(
    key=_COOKIE_NAME, value=FIN_DATA_TOKEN,
    httponly=True, samesite="lax",
    max_age=60 * 60 * 24 * 30,
)
```

Cookie 设置了 `httponly=True` 和 `samesite="lax"`，但缺少 `secure=True`。在 HTTPS 部署环境下，不设置 `secure` 标志意味着 cookie 可能通过 HTTP 传输。

**改进建议**：根据部署环境动态设置 `secure` 标志：
```python
secure = not _is_dev_mode()  # 生产环境强制 secure
```

#### 3.4 【中】`/api/v1/admin/stats/usage` 端点无鉴权保护

**文件**: `app/main.py` 第 157-170 行

`usage_stats` 和 `reset_stats` 端点虽然在 token 中间件保护下，但没有像 cron 路由那样的管理密码二次验证。`reset_stats` 是 POST 端点，允许任何持有 token 的用户重置统计数据。

**改进建议**：`/api/v1/admin/*` 路径应添加管理密码保护。

#### 3.5 【中】SQL 构建使用 f-string 但参数已安全

审查了以下文件中的 f-string SQL 构建：
- `routes/tushare_fina_routes.py` 第 255 行
- `routes/tushare_hk_routes.py` 第 88 行
- `routes/health_routes.py` 第 92 行
- `scripts/cleanup_tables.py` 第 90, 106 行

这些 f-string 中插入的变量均来自代码内部定义的表名/列名常量，不接受用户输入，因此不构成 SQL 注入风险。但 `routes/health_routes.py` 中的 `_quote_ident` 函数（第 73-82 行）是良好的防御实践，值得推广到其他使用 f-string 构建 SQL 的位置。

#### 3.6 【低】`.env.example` 中有示例密码

**文件**: `.env.example` 第 19 行: `DB_PASSWORD=change-me`

虽然这只是示例文件，但新开发者可能直接复制使用。建议改为空值或更明确的占位符。

---

### 4. 性能

#### 4.1 【高】`_adapt_sql` 每次 SQL 执行都运行全量正则替换

**文件**: `core/db_connection.py` 第 46-115 行

每次 MySQL cursor 执行 SQL 时，都会调用 `_adapt_sql(sql, for_mysql=True)`，其中包含：
- 约 15 个保留字的 `re.sub` 循环（第 89-94 行）
- 约 40 个 SQL 关键字的字符串替换循环（第 109-112 行）
- 多个正则替换（`INSERT OR REPLACE`、`ON CONFLICT`、`substr`、`date` 等）

在高频查询场景下，这些正则操作虽然单次耗时不大，但积累起来是可观的性能开销。

**改进建议**：
- 对常用 SQL 语句使用 `functools.lru_cache` 缓存适配结果
- 或将 SQL 适配移到应用启动时（对 DDL）和模板定义时（对 DML），而非每次执行时

#### 4.2 【中】`jobs/job_manager.py` 每次操作都新建和关闭连接

**文件**: `jobs/job_manager.py`

`_conn()` 函数简单调用 `get_connection()`，每次 `create_job`、`get_job`、`update_progress` 等操作都从连接池 checkout-return 一次。`create_job`（第 127-155 行）在创建任务后立即关闭连接，然后调 `get_job` 又开一次连接，再调 `append_log` 又开一次——一次创建操作至少 3 次连接 checkout。

**改进建议**：批量操作应在同一个连接上下文中完成。

#### 4.3 【中】`onepage/routes.py` 内部 HTTP 反查效率

**文件**: `onepage/routes.py`（1643 行）

OnePage 聚合端点通过 `httpx.AsyncClient` 内部反查 `http://127.0.0.1:8000` 的其他 API 端点来获取数据。虽然 `asyncio.gather` 实现了并发，但每次反查都要经过完整的 HTTP 栈（序列化 → TCP → 反序列化），增加了不必要的延迟。

**改进建议**：对于内部调用，可以直接调用底层的 Python 函数而非走 HTTP，或使用 FastAPI 的 `TestClient` / 内部 ASGI 调用。

#### 4.4 【低】`adapt_schema` 对大量索引列做正则替换

**文件**: `core/db_connection.py` 第 917-984 行

`adapt_schema` 在处理索引列的 VARCHAR(512) → VARCHAR(191) 转换时，对每个索引列都做一次全文正则扫描。对于包含大量索引的建表语句，这个过程的时间复杂度为 O(n*m)（n=索引列数, m=SQL 长度）。

不过由于 DDL 执行频率低且已有进程级去重（`_SCHEMA_EXECUTED`），实际影响不大。

---

### 5. 架构与设计模式

#### 5.1 【高】数据访问层缺乏抽象

当前项目没有统一的 Repository/DAO 层。数据库操作散布在：
- `core/db.py`：3097 行的 "上帝模块"，包含所有数据源的 CRUD
- `jobs/job_manager.py`：任务表的 CRUD
- `cron/cron_store.py`：定时任务表的 CRUD
- `crawl/*.py`：各爬虫脚本直接写入数据库
- `industry_leaders/store.py`：行业龙头池 CRUD
- `services/paper_trade.py`：模拟交易 CRUD

每个模块都直接操作 SQL，没有统一的查询构建和结果映射。

**改进建议**：引入轻量级的 Repository 模式或使用 SQLAlchemy Core 进行统一的数据访问。

#### 5.2 【高】双数据库后端的透明适配增加了架构复杂度

`db_connection.py` 中的 SQLite/MySQL 双后端适配层（`_adapt_sql`、`adapt_schema`、Wrapper 类族）虽然实现了目标，但带来的复杂度超出了收益：

- 6 个 Wrapper 类（`_MySQLCursorWrapper`、`_MySQLConnectionWrapper`、`_SQLiteConnectionWrapper`、`_SQLiteCursorWrapper`、`_Row`、`MySQLConnectionPool`）
- 运行时正则转换层
- 每个新增的 SQL 特性都需要在两个方言中维护

如果 SQLite 仅用于开发环境，可以考虑：在开发环境也使用 MySQL（Docker），或使用 SQLAlchemy 统一方言。

#### 5.3 【中】路由注册方式不统一

**文件**: `app/main.py` 第 345-667 行

路由注册采用了两种不同模式：
1. 直接 `from xxx import router; app.include_router(router)` — 失败即崩溃
2. `try: from xxx import router; app.include_router(router) except: print(...)` — 静默降级

约 10 个路由使用 try/except 模式（如 jobs_router、web_quote_router、xtick_router 等），其余直接导入。没有统一的路由注册策略。

**改进建议**：定义一个路由注册配置表，统一处理可选和必选路由的加载逻辑。

#### 5.4 【中】配置管理分散

配置来源多且无统一管理：
- `core/db_config.py`：自实现 `.env` 解析（第 31-47 行）
- 各模块直接 `os.getenv()`：如 `YAHOO_CACHE_SQLITE_PATH`（db_connection.py 第 39 行）
- JSON 配置文件：`config/*.json`
- 硬编码常量：如 `UT_TOKEN`、`MAX_FLASH_PER_DAY` 等

**改进建议**：统一使用 pydantic-settings 或类似工具管理所有配置。

#### 5.5 【低】事件驱动模式缺失

startup/shutdown 使用了已被 FastAPI 标记为 deprecated 的 `@app.on_event("startup/shutdown")`，应迁移到 lifespan context manager。

---

### 6. 测试覆盖

#### 6.1 【高】测试覆盖不完整

**文件**: `tests/` 目录有 67 个测试文件，但对比 416 个源文件，覆盖率约 16%。

**已覆盖的模块**：
- `core/db_connection.py` — 连接池测试 (`test_db_connection_pool.py`)
- `core/db.py` — 基础查询 (`test_db.py`)
- `jobs/handlers.py` — 部分 handler (`test_jobs_handlers.py`)
- `routes/` — 大部分路由有基础测试
- `crawl/crawl_ths_flash.py` — 爬虫测试

**缺失测试的关键模块**：
- `core/a_share_market.py`（5034 行）— 无测试
- `core/fund_market.py`（3548 行）— 无测试
- `composite_routes/` 大部分 dossier — 无测试
- `services/paper_trade.py`（1087 行）— 仅有 `test_paper_trade_partial_close.py`
- `onepage/routes.py`（1643 行）— 无直接测试
- `onepage/cards.py`（2178 行）— 无测试
- `core/db_connection.py` 中的 `_adapt_sql` 和 `adapt_schema` — 无专项正则测试
- `data_mirror/` — 仅部分测试

#### 6.2 【中】测试质量评估

已有测试的质量总体良好：
- 使用了临时数据库 fixture (`conftest.py` 的 `temp_db`、`db_with_data`)
- Mock 使用规范（`monkeypatch`、`Mock`）
- 有边界条件测试（如 `test_paper_trade_partial_close.py`、`test_symbol_utils.py`）

但也存在一些问题：
- 部分测试过于简单，如 `test_query_api.py` 只检查 JSON 输出结构（2 个测试）
- 缺少集成测试（端到端 HTTP 请求测试）
- 缺少性能/压力测试
- 缺少并发安全性测试（如连接池在高并发下的行为）

#### 6.3 【低】测试文件中有非测试文件

`onepage/test_query_history.py` 和 `onepage/test_interpret.py` 位于 `onepage/` 目录而非 `tests/` 目录，违反了项目的测试文件组织约定。

---

## 三、值得肯定的优点

### 1. 安全意识强

- **Token 鉴权设计周全**：三种认证方式（Header / Cookie / Query），localhost 旁路合理，使用 `secrets.compare_digest` 防时序攻击（`app/main.py` 第 260 行）
- **管理密码纵深防御**：cron 和模拟交易写操作在 token 之上再加管理密码校验（`cron_routes.py` 第 38-61 行），使用 `hmac.compare_digest`
- **生产环境隔离硬闸**：`core/db_config.py` 第 82-94 行的 import 期检查，防止开发代码意外连接生产数据库
- **CORS 安全**：显式拒绝 `*` 通配，要求列出具体 origin（`app/main.py` 第 193-197 行）
- **错误信息脱敏**：`core/_error_utils.py` 只向客户端返回 `trace_id`，不泄露内部信息
- **全局异常处理器**：安全地只暴露 `trace_id`，完整异常记录到服务端日志（`app/main.py` 第 317-339 行）
- **敏感凭据外置**：DB 密码从 `.env` 迁移到 `/etc/fin-data-prod.env`（systemd 注入）

### 2. 数据库连接池设计精良

`core/db_connection.py` 的 `MySQLConnectionPool` 实现：
- **有界池**：`max_size` 控制上限，防止连接泄漏导致 OOM
- **健康检查**：checkout 时 `ping(reconnect=False)` 验证连接可用性（第 496-500 行）
- **归还时回滚**：防止事务跨 checkout 泄漏（第 618 行）
- **fork 安全**：子进程自动重置池状态（第 470-487 行）
- **超时 profile**：不同业务场景可用不同的连接/读/写超时（第 510-609 行）
- **可观测性**：`status()` 方法暴露无凭据的池快照给健康检查（第 466-468 行）
- **atexit 注册**：进程退出时自动关闭池（第 669 行）

### 3. 优雅的降级策略

- **数据源多级降级**：`_fetch_symbol_kline`（`jobs/handlers.py` 第 660-718 行）对 Tushare 失败的港美标的，依次尝试 mirror → yfinance → yahoo_v8 → 快速失败
- **新闻源降级**：`api_routes.py` 的 `_search_ths_flash_with_fallback`（第 106-177 行）在 ths_flash 不可用或数据停滞时自动切换东财全球资讯
- **组件级降级**：startup 中各组件（DB、行业龙头池、cron、data_mirror）独立初始化，单个失败不影响整体启动
- **路由级降级**：可选路由（xtick、finnhub、qieman 等）使用 try/except 加载，失败时仅打印 warning

### 4. 良好的运维可观测性

- **健康检查仪表板**：`routes/health_routes.py` 提供 `/health` 和 `/health/dashboard` 两级健康检查
- **请求统计**：进程内请求计数（`app/main.py` 第 142-170 行），区分探针流量和用户流量
- **连接池状态**：暴露无凭据的池快照给运维
- **结构化日志**：任务系统有完整的日志记录（`job_manager.py` 的 `append_log`）
- **数据新鲜度监控**：`health_routes.py` 检查各数据表的最新日期，超过阈值标记为 stale

### 5. 代码文档质量高

- 模块级 docstring 详尽，如 `core/db_connection.py`、`cron/cron_store.py` 的顶部注释清晰地说明了设计目标和使用方法
- README.md 是一份完整的项目文档（约 270 行），覆盖了架构、部署、运维、安全等各方面
- 关键设计决策有详细注释，如 CORS 安全策略（`app/main.py` 第 180-189 行）、Token 鉴权设计（第 214-226 行）
- XTick 退役的处置非常专业：代码硬停、cron_tasks 全部 `enabled=0`、guard 三层防护、API 兼容保留但标注 stale

### 6. 进程级 TTL+LRU 缓存设计精巧

`core/ttl_lru.py` 用时间桶注入 `lru_cache` key 的方式实现了 TTL 失效，无额外依赖、无锁竞争、代码仅 50 行，适合"几乎不变"的参考数据场景。

---

## 四、改进优先级建议

### P0（建议立即修复）

| 编号 | 问题 | 影响 |
|------|------|------|
| 3.1 | 硬编码东财 UT_TOKEN | 安全规范合规 |
| 2.1 | `_call_with_timeout` 线程泄漏 | 生产稳定性 |
| 2.2 | `_retryable` 中文字符串匹配 | 重试逻辑可靠性 |

### P1（建议短期内改进）

| 编号 | 问题 | 影响 |
|------|------|------|
| 1.1 | `main.py` 过度膨胀 | 可维护性 |
| 1.2 | `handlers.py` 过长+深嵌套 | 可维护性 |
| 5.1 | 数据访问层缺乏抽象 | 架构清晰度 |
| 6.1 | 测试覆盖不完整 | 质量保障 |
| 4.1 | `_adapt_sql` 性能开销 | 查询性能 |

### P2（建议中期规划）

| 编号 | 问题 | 影响 |
|------|------|------|
| 1.3 | 多个模块超 1000 行 | 可维护性 |
| 1.4 | `core/db.py` 职责不清 | 模块解耦 |
| 3.3 | Cookie 缺少 secure 标志 | 安全性 |
| 3.4 | admin stats 端点缺管理密码 | 安全性 |
| 4.3 | OnePage 内部 HTTP 反查 | 性能优化 |
| 5.3 | 路由注册方式不统一 | 一致性 |
| 5.4 | 配置管理分散 | 运维效率 |

---

## 五、总结

fin-data 是一个功能丰富、架构设计有思考的金融数据服务项目。其安全设计（Token 鉴权、生产隔离、CORS 策略、错误脱敏）、数据库连接池实现、多级数据源降级策略、以及运维可观测性方面表现出较高的工程素养。文档质量也值得称赞。

主要改进方向集中在**代码模块化**（多个超大文件需要拆分）、**数据访问层抽象**（引入 Repository 模式）、**测试覆盖度提升**（核心业务逻辑缺少测试）、以及**性能优化**（SQL 适配层缓存）。安全方面需要处理硬编码 token 和 Cookie secure 标志的遗留问题。

整体代码质量评分：**7/10**

- 功能完备性：9/10
- 安全性：8/10
- 可维护性：6/10（超大文件、缺乏模块分层）
- 测试质量：5/10（覆盖率不足）
- 性能：7/10
- 文档质量：9/10
