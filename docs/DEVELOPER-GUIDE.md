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

### 7.2 SQLite 并发

SQLite 不支持高并发写入。在多个爬虫同时运行时可能遇到 `database is locked` 错误。当前的 `get_connection()` 每次创建新连接，没有连接池。

**临时处理**：错开爬虫的 cron 时间（当前已经是 15/20/26/33/45 分钟错开）。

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
