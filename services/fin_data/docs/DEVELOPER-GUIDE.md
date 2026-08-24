# fin-data 开发者指南

本文档面向需要扩展 fin-data 功能的开发者，包含添加新数据源、策略、实时接口的完整步骤和规范。

---

## 1. 添加新的存储型数据源（完整 Checklist）

以添加一个名为 `my_source` 的数据源为例。

### Step 1: 定义数据库表（db.py）

在 `SCHEMA_SQL` 字符串末尾添加建表语句：

```sql
-- 我的数据源
CREATE TABLE IF NOT EXISTS my_source (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    date            TEXT NOT NULL,          -- YYYY-MM-DD
    symbol          TEXT NOT NULL,
    name            TEXT NOT NULL,
    value           REAL,
    raw_json        TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_my_source_date ON my_source(date);
CREATE INDEX IF NOT EXISTS idx_my_source_symbol_date ON my_source(symbol, date);
```

**约定**：
- 所有日期字段统一用 `TEXT`，格式 `YYYY-MM-DD`
- 必须有 `date` 列和 `created_at` 列
- 建议保留 `raw_json TEXT` 存原始数据
- 用 `CREATE TABLE IF NOT EXISTS` 保证幂等
- 为 `date` 列建索引（查询最频繁的维度）

然后在同一文件中实现 CRUD 函数：

```python
# ──────────── my_source ────────────

def upsert_my_source_day(items: list[dict], date_str: str, db_path=None):
    """写入一天的数据（先删后插）"""
    conn = get_connection(db_path)
    try:
        conn.execute("DELETE FROM my_source WHERE date = ?", (date_str,))
        created_at = datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
        for item in items:
            conn.execute(
                "INSERT INTO my_source (date, symbol, name, value, raw_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (date_str, item["symbol"], item["name"], item.get("value"),
                 json.dumps(item, ensure_ascii=False), created_at),
            )
        conn.commit()
        return len(items)
    finally:
        conn.close()

def list_my_source_by_date(date_str: str, db_path=None) -> list[dict]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM my_source WHERE date = ? ORDER BY id", (date_str,)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()

def list_my_source_dates(db_path=None) -> list[str]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT DISTINCT date FROM my_source ORDER BY date DESC"
        ).fetchall()
        return [r["date"] for r in rows]
    finally:
        conn.close()

def search_my_source(keyword: str, limit=100, db_path=None) -> list[dict]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM my_source WHERE name LIKE ? OR symbol LIKE ? "
            "ORDER BY date DESC, id DESC LIMIT ?",
            (f"%{keyword}%", f"%{keyword}%", limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()

def count_my_source_by_date(date_str: str, db_path=None) -> int:
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT COUNT(*) as cnt FROM my_source WHERE date = ?", (date_str,)
        ).fetchone()
        return row["cnt"] if row else 0
    finally:
        conn.close()

def get_my_source_latest(limit=20, db_path=None) -> list[dict]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM my_source ORDER BY date DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
```

### Step 2: 编写爬虫脚本（crawl_my_source.py）

```python
#!/usr/bin/env python3
"""my_source 数据爬虫"""
import json, os, requests
from datetime import datetime

DATA_DIR = os.path.join(os.path.dirname(__file__), "data", "my_source")

def crawl(date_str=None):
    os.makedirs(DATA_DIR, exist_ok=True)
    if not date_str:
        date_str = datetime.now().strftime("%Y-%m-%d")

    # 1. 从外部 API 获取数据
    resp = requests.get("https://api.example.com/data", timeout=30)
    resp.raise_for_status()
    items = resp.json().get("data", [])

    # 2. 保存原始 JSON（归档用）
    json_path = os.path.join(DATA_DIR, f"{date_str}.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)

    # 3. 写入数据库
    from db import upsert_my_source_day
    count = upsert_my_source_day(items, date_str)
    print(f"my_source: {date_str} 写入 {count} 条")
    return count

if __name__ == "__main__":
    crawl()
```

### Step 3: 注册到数据源表（sources.py）

```python
# 1. 添加常量
SOURCE_MY_SOURCE = "my_source"

# 2. 添加 handler 工厂函数
def _my_source_handlers():
    from db import (
        list_my_source_dates,
        list_my_source_by_date,
        search_my_source,
        get_my_source_latest,
        count_my_source_by_date,
    )
    return {
        "list_dates": list_my_source_dates,
        "list_by_date": list_my_source_by_date,
        "list_by_date_range": lambda start, end: list_my_source_by_date(start),  # 简化实现
        "list_by_date_or_range": lambda date=None, start=None, end=None: (
            list_my_source_by_date(date) if date else []
        ),
        "list_premarket": lambda date: [],  # 不支持则返回空
        "search": search_my_source,
        "get_latest": get_my_source_latest,
        "get_by_id": lambda id: None,  # 不支持则返回 None
        "count_by_date": count_my_source_by_date,
    }

# 3. 在 SOURCES 字典中注册
SOURCES[SOURCE_MY_SOURCE] = {
    "id": SOURCE_MY_SOURCE,
    "name": "我的数据源",
    "description": "数据源描述",
    "handlers": None,
}

# 4. 在 _get_handlers() 中添加分支
def _get_handlers(source_id):
    ...
    if source_id == SOURCE_MY_SOURCE:
        return _my_source_handlers()
    ...
```

### Step 4: 注册定时任务（cron_store.py）

在 `SOURCE_COMMANDS` 字典中添加：

```python
SOURCE_COMMANDS = {
    ...
    "my_source": ["python3", "crawl_my_source.py"],
}
```

### Step 5: 创建 OpenClaw 技能（可选）

在 `skills/` 目录创建 `fin-data-my-source/SKILL.md`：

```markdown
---
name: fin-data-my-source
description: 查询我的数据源。支持按日期查询、关键词搜索。
---

# fin-data-my-source

## 日期与时区开发约定（2026-08-24 起强制）

- **一律用北京时间（UTC+8）**：当前时刻用 `core/_timeutil.py` 的 `BJ_TZ` / `beijing_now_iso()`；A股日期用 `core/trade_date.py`（`today_bj`/`session_trade_date`/`is_intraday_session`/`last_completed_trade_date(cutoff=...)`）。**禁止**裸 `datetime.now()` / `date.today()`（绑宿主，改 TZ 即错）。
- **对外时间字段必须带 `+08:00`**（`as_of`/`fetched_at`/`fetch_time`…）；naïve 字符串视为北京墙钟；前端 `parseTimeStr` 只按 +08:00 解释。
- 日期逻辑优先级：库表数据就绪口径（MAX）> `resolve_trade_date` > `last_completed_trade_date`；龙虎榜/两融等 T 日数据用 cutoff="17:30" 或库表 MAX，**不要**用默认 15:00 切日。

## 使用方式
HTTP 调用 fin-data API：
- 按日期: GET http://localhost:8000/api/v1/sources/my_source/list?date=YYYY-MM-DD
- 搜索: GET http://localhost:8000/api/v1/sources/my_source/search?q=关键词&limit=50
- 最新: GET http://localhost:8000/api/v1/sources/my_source/latest?limit=20
```

在 `openclaw.json` 的 `skills.entries` 中注册：

```json
"fin-data-my-source": { "enabled": true }
```

### 完成后验证

```bash
# 1. 重启服务使 schema 生效
bash deploy.sh restart

# 2. 检查表是否创建
sqlite3 data/fin_data.db ".schema my_source"

# 3. 手动运行爬虫
.venv/bin/python3 crawl_my_source.py

# 4. 通过 API 查询
curl "http://localhost:8000/api/v1/sources" | jq '.[] | select(.id=="my_source")'
curl "http://localhost:8000/api/v1/sources/my_source/dates"
```

---

## 2. 添加新的实时数据源

实时数据源不存储到 SQLite，直接从外部 API 获取并返回。

### Step 1: 创建处理模块（realtime_my_live.py）

```python
#!/usr/bin/env python3
"""我的实时数据接口"""
import requests
from typing import List, Dict

def fetch_my_live_data(params: dict) -> List[Dict]:
    resp = requests.get("https://api.example.com/live", params=params, timeout=15)
    resp.raise_for_status()
    return resp.json().get("data", [])
```

### Step 2: 注册路由（query_api.py）

在 `if HAS_FASTAPI:` 块中添加：

```python
@app.get("/api/v1/realtime/my-live")
def api_my_live(param1: str = Query(...)):
    from realtime_my_live import fetch_my_live_data
    items = fetch_my_live_data({"param1": param1})
    return {"count": len(items), "items": items}
```

### Step 3: 创建技能

同上，创建 `skills/fin-data-my-live/SKILL.md` 并注册到 openclaw.json。

---

## 3. 添加新的策略

策略从多个数据源取数据，组合分析产出结果。

### Step 1: 在 strategies/strategies.py 中实现

```python
def run_my_strategy(date_str: str, top_n: int = 50) -> dict:
    """我的策略：描述策略逻辑"""
    from db import list_xxx_by_date, list_yyy_by_date

    # 获取数据
    data_x = list_xxx_by_date(date_str)
    data_y = list_yyy_by_date(date_str)

    # 组合逻辑
    result = ...  # 你的策略算法

    return {
        "strategy_id": "my_strategy",
        "strategy_name": "我的策略",
        "date": date_str,
        "item_count": len(result),
        "items": result,
    }
```

### Step 2: 注册到策略列表

在 `list_strategies()` 的返回列表中添加：

```python
{"id": "my_strategy", "name": "我的策略", "description": "..."}
```

### Step 3: 注册路由

在 `strategy_routes.py` 中添加：

```python
@router.get("/strategies/my_strategy")
def api_my_strategy(date: str = Query(...), top: int = Query(50)):
    from strategies.strategies import run_my_strategy
    return run_my_strategy(date, top)
```

---

## 4. Handler 接口规范

每个数据源的 handler 工厂函数应返回以下结构的字典：

```python
{
    # ---- 必须实现 ----
    "list_dates":          Callable[[], list[str]],
    "list_by_date":        Callable[[str], list[dict]],
    "list_by_date_range":  Callable[[str, str], list[dict]],
    "search":              Callable[[str, int], list[dict]],    # (keyword, limit)
    "get_latest":          Callable[[int], list[dict]],         # (limit)
    "count_by_date":       Callable[[str], int],

    # ---- 可选（不实现则返回 [] 或 None） ----
    "get_by_id":           Callable[[int], dict | None],
    "list_premarket":      Callable[[str], list[dict]],
    "list_by_date_or_range": Callable[[str|None, str|None, str|None], list[dict]],
}
```

**返回格式约定**：
- 日期列表：`["2026-04-03", "2026-04-02", ...]`（降序）
- 数据列表：`[{"date": "...", "symbol": "...", ...}, ...]`
- 单条数据：`{"id": 123, "date": "...", ...}` 或 `None`
- 计数：`int`

---

## 5. 数据库 Schema 约定

| 约定 | 说明 |
|------|------|
| 日期列 | `TEXT` 类型，格式 `YYYY-MM-DD` |
| 时间戳列 | `INTEGER` 类型（Unix 秒） |
| 创建时间 | `created_at TEXT NOT NULL`，格式 `YYYY-MM-DDTHH:MM:SS+08:00` |
| 原始数据 | `raw_json TEXT`，保留上游完整 JSON |
| 去重策略 | 推荐 `UNIQUE INDEX` 而非 `INSERT OR REPLACE`（保留自增 ID） |
| 索引 | 必须为 `date` 列建索引；高频查询列建复合索引 |
| 建表语句 | 必须用 `CREATE TABLE IF NOT EXISTS`（幂等） |

---

## 6. 测试

### 运行已有测试

```bash
cd /root/.openclaw/extensions/fin-data
.venv/bin/python3 -m pytest tests/ -v
```

### 为新数据源添加测试

在 `tests/` 目录创建 `test_my_source.py`：

```python
import pytest
from db import init_db, get_connection, upsert_my_source_day, list_my_source_by_date

@pytest.fixture
def db_path(tmp_path):
    path = str(tmp_path / "test.db")
    init_db(path)
    return path

def test_upsert_and_query(db_path):
    items = [{"symbol": "600000", "name": "浦发银行", "value": 10.5}]
    upsert_my_source_day(items, "2026-04-01", db_path)
    result = list_my_source_by_date("2026-04-01", db_path)
    assert len(result) == 1
    assert result[0]["symbol"] == "600000"
```

---

## 7. 常见坑和注意事项

### 7.1 循环导入

`sources.py` 的 handler 工厂中 import db 函数时，**必须在函数内部 import**（lazy import），不能在模块顶部。否则会触发循环导入：

```python
# 正确
def _my_source_handlers():
    from db import list_my_source_by_date  # 函数内 import
    return {"list_by_date": list_my_source_by_date}

# 错误
from db import list_my_source_by_date  # 顶部 import → 循环依赖
```

### 7.2 SQLite 并发 / MySQL 连接池

- **SQLite**：不支持高并发写入。多爬虫同时跑可能遇到 `database is locked`。当前 `get_connection()` 每次新建连接。临时处理：错开爬虫 cron 时间（当前 15/20/26/33/45 分钟错开）。
- **MySQL（阿里云 RDS）**：`db_connection.py` 已接入**线程级连接池**（`threading.local`）。第一次 `get_connection()` 在该线程里真建连接，后续复用；`close()` 对池化连接只 `rollback` 清事务，不真关。坏连接自动剔除重建。FastAPI 的 anyio threadpool 里每个 worker 线程各持一个长连接，不会互相串扰。

不要绕过这层直接 `import pymysql; pymysql.connect(...)`，会失去连接复用和 SQL 适配。

### 7.3 SSL 证书问题

部分上游 API（同花顺、选股宝等）的证书链不完整，爬虫中已经禁用了 SSL 验证。添加新爬虫时如果遇到 SSL 错误，可以用 `verify=False`，但要在代码注释中说明原因。

### 7.4 爬虫的 state.json

每个爬虫在 `data/{source}/` 目录下维护一个 `state.json`，记录上次爬取位置（如最新的 seq/page/timestamp）。新爬虫如果需要增量爬取，也应使用相同模式。

### 7.5 情绪分析子包

情绪分析代码位于 `sentiment/` 子包中，使用相对 import（`from sentiment import config`）。
如需修改情绪分析模块，注意以下文件关系：

- `crawl_sentiment.py`（根目录）— 定时爬虫入口，调用 `sentiment/` 子包
- `sentiment/scraper.py` — 社区帖子采集
- `sentiment/analyzer.py` — NLP 情感分析（SnowNLP + jieba + 金融词典）
- `sentiment/multi_factor.py` — 五因子模型 + 操作建议（直接调用 `db.py` 和 `strategies/`）
- `sentiment/report_generator.py` — Jinja2 HTML 报告生成
- `sentiment/config.py` — 子包专属配置（情感阈值、因子权重、操作建议映射等）

情绪分析模块直接调用 fin-data 的数据库函数和策略函数（不走 HTTP），例如：
```python
from db import get_latest  # 同花顺快讯
from strategies import run_org_consensus  # 机构共识策略
```

### 7.6 时区

所有时间使用 **北京时间 (UTC+8)**。db.py 中定义了：
```python
BEIJING_TZ = timezone(timedelta(hours=8))
```
创建时间统一用 `datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")`。

### 7.7 MySQL SQL 适配与 DDL 坑 🆕

`db_connection.py` 的适配层处理了 SQLite → MySQL 的大部分语法差异，**写新代码时仍可以继续用 SQLite 风格**（`?` 占位符、`INSERT OR REPLACE`、`ON CONFLICT ... DO UPDATE SET ... excluded.x`、`substr` 等）。

需要留意：

- **保留字列名**：`date`/`rank`/`status`/`level`/`action`/`time`/`name`/`change` 等在适配器会自动反引号，但仅匹配列定义行；**DML 里写 WHERE date=?** 会触发反引号规则——注意字符串字面量里的同名词（如 `'open'`）可能被误当列名。如果出现 `'` ``open`` `'` 这种奇葩，用参数化传入（`WHERE status=%s`）而不是写死 `'open'` 字面量。
- **DDL key 长度**：MySQL utf8mb4 下 VARCHAR(512) = 2048B，两列复合索引就超 3072B 限制。适配器已给 `CREATE INDEX` 涉及的 VARCHAR 列自动加 `(191)` 前缀索引。**新写的 schema 不需要自己加前缀**，直接写 `CREATE INDEX idx_x ON tab(col1, col2)` 即可。
- **UNIQUE 语义降级**：`CREATE UNIQUE INDEX ... WHERE cond` 是 SQLite/PostgreSQL 独有的过滤索引，MySQL 里会被适配器剥掉 `WHERE`。若你确实需要子集唯一，业务层自行保证，或用 MySQL 8 生成列 + UNIQUE。
- **老表列类型残留**：从 SQLite 迁过来的老表列可能仍是 VARCHAR(512)。新 DDL 里 `CREATE TABLE IF NOT EXISTS` 不会改列类型。如果触发 key-length 报错，前缀索引已兜底；实在要彻底修正只能 `ALTER TABLE ... MODIFY col VARCHAR(191)`。
- **cursor 位置访问**：MySQL 返回 dict 行，但 `_MySQLCursorWrapper` 包成 `_Row`（dict 子类）支持 `row[0]` 和 `row['col']` 双访问——老代码两种用法都兼容。

### 7.8 爬虫入库去重 🆕

新写的 upsert 必须用 `INSERT ... ON CONFLICT(unique_key) DO UPDATE SET col=excluded.col`。确保：

1. 表上有真正的 UNIQUE 索引（跑一次冒烟测试；MySQL 下可能因为历史 key-length 问题建不成功，需要配合 `(191)` 前缀 + 业务层保证）
2. 唯一键覆盖业务"自然键"（如 `(source_id, date, plate_code)`）
3. 适配器会把 SQL 改写成 `ON DUPLICATE KEY UPDATE ... =VALUES(...)`，你**不用**手动写两份

历史上 yp_topic 就是因为 UNIQUE 索引建失败一直累积重复数据，后来用 `scripts/fix_yp_topic_dups.py` 一次性清理 + 重建。

### 7.9 密码闸门 🆕

所有"改变系统状态"的端点（cron CRUD/执行/日志，paper-trade 的 refresh/execute/close-due）都要加：

```python
from cron_routes import require_admin_password
from fastapi import Depends

@router.post("/my/sensitive/op", dependencies=[Depends(require_admin_password)])
def my_sensitive_op(...): ...
```

前端配套使用 `window.FD.apiAdmin(path, options)`，会自动：
- 从 sessionStorage 读取缓存的密码
- 首次调用弹 Claude 风格密码模态（`promptAdminPassword`）
- 请求时附 `X-Admin-Password` 头
- 401 自动清缓存重问；503 提示服务端未配置环境变量

新写"纯读"端点则不要加依赖，保持公开。

### 7.10 金十 MCP 新接口 🆕

`jin10_handler.py` 现在是完整的 MCP over HTTP 客户端（非 mcporter CLI 依赖）。要加新工具：

1. 在 `Jin10MCPClient` 上加方法：`return self.call_tool("tool_name", {...}).get("data", {})`
2. `call_tool` 会自动处理 initialize / notifications/initialized / session-id / SSE 解析 / structuredContent 优先 + content[0].text 回退 / isError 业务错误
3. 如果工具失败，上层用 `_safe()` 包装返回默认值（`[]` 或 `{}`），避免整个 HTTP 500

环境变量：`JIN10_MCP_TOKEN`（Bearer 后面的 token 本身，不带 "Bearer " 前缀，适配器会处理）；`JIN10_MCP_ENDPOINT` 可选覆盖。


---

## 8. XTick 风格补充源接入先例（2026-08-23）🆕

XTick（http://api.xtick.top，白银档）是不走 `sources.py` 注册表的另一类接入范式：**专用前缀路由 + MySQL 直写 + `BUILTIN_CRON_TASKS` 内置 cron**。新增「补充源」可照此拆分（先例文件：`clients/xtick_client.py` / `crawl/crawl_xtick.py` / `routes/xtick_routes.py` / `migrations/20260823_xtick_*.sql`）：

1. **客户端** `clients/xtick_client.py`：异步 httpx 封装；构造时从 env 读 `XTICK_TOKEN` / `XTICK_BASE_URL`（缺失即抛错）；`request_interval` 全局限速（默认 0.35s）；异常封装为 `XTickRequestError` / `XTickHistoryWindowError`，路由层转 502。
2. **采集** `crawl/crawl_xtick.py`：单脚本多任务（`--task`：`minute1m` / `amount` / `shareholdercount` / `topholder` / `topflowholder` / `sharecapital` / `news` / `limitboard` / `emotion` / `auction` / `moneyflow` / `all`），`--trade-date` / `--fund-limit` / `--start-date` 等参数；MySQL 直写（`pymysql` + `ON DUPLICATE KEY UPDATE` 幂等 upsert），**不走 `core/dual_write.py`**。
3. **建表** `migrations/20260823_xtick_*.sql`：`CREATE TABLE IF NOT EXISTS` 幂等；执行脚本参考 `scripts/apply_xtick_high_freq.py`（拆语句执行 + 执行后按 `EXPECTED` 校验）。
4. **路由** `routes/xtick_routes.py`：`APIRouter(prefix="/api/v1/xtick")`；落库查询走 `core.db.get_connection`，读穿端点直连上游并加 5 秒 TTL 内存缓存；symbol 归一（`000001` / `600000.SH` / `sh600000` / `hk00700`…）与 type 映射（1=A 股 2=指数 3=港股 4=ETF 5=可转债）。
5. **cron**：`cron_store.py` 的 `SOURCE_COMMANDS`（命令映射）+ `BUILTIN_CRON_TASKS`（label / cron_expr / enabled 默认值）。**坑**：`_ensure_builtin_cron_tasks` 在服务启动时按默认值 UPDATE 覆盖 cron_tasks，**PATCH API 改 enabled 重启即被重置**——要持久化启用状态必须改 `BUILTIN_CRON_TASKS` 默认值。
6. **权限**：上游按档位给权限，接入前先确认可用接口清单；无权限的任务仍可注册但会失败（白银档 `core/*` / `hot/*` / `quant/*` 为 NO_PERM，`news` / `limitboard` 任务留待升级）。
