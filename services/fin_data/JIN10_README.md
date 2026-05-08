# 金十数据接入（fin-data）

## 接入方式

自 2026-04 起，金十数据走**标准 MCP over HTTP**（JSON-RPC 2.0），不再依赖外部 `mcporter` CLI 或临时 HTTP 回退。

- 端点：`https://mcp.jin10.com/mcp`（可通过 `JIN10_MCP_ENDPOINT` 覆盖）
- 鉴权：Bearer token，通过 `JIN10_MCP_TOKEN` 环境变量配置
- 协议版本：`2025-11-25`
- 传输：HTTP POST + Server-Sent Events

### 握手流程

```
initialize → notifications/initialized → tools/list → tools/call
```

首次 `initialize` 响应可能下发 `Mcp-Session-Id` 响应头，客户端会自动在后续请求里回传。

### 结果读取

1. 优先读 `result.structuredContent`（整个 `{"data": {...}}` 结构）
2. 回退 `result.content[0].text` 尝试按 JSON 反序列化
3. `result.isError = true` → 抛 `Jin10MCPError`
4. JSON-RPC 层 `error` → 同样抛错

## 配置

`.env` 文件：

```ini
# 只填 sk- 开头的 token 本身，不带 Bearer 前缀
# 若不小心带了 / 被外层引号包了，代码会自动清洗
JIN10_MCP_TOKEN=sk-xxxxxxxxxxxxxxxxxxxxxx

# 可选，默认指向官方端点
# JIN10_MCP_ENDPOINT=https://mcp.jin10.com/mcp
```

## 已支持工具

| 工具 | Python 封装 | 用途 |
|------|------------|------|
| `get_quote(code)` | `client.get_quote(code)` | 指定品种实时报价 |
| `get_kline(code, time?, count?)` | `client.get_kline(...)` | 指定品种 K 线 |
| `list_flash(cursor?)` | `client.list_flash(cursor)` | 最新快讯（cursor 翻页） |
| `search_flash(keyword)` | `client.search_flash(keyword)` | 关键词搜索快讯 |
| `list_news(cursor?)` | `client.list_news(cursor)` | 最新资讯 |
| `search_news(keyword, cursor?)` | `client.search_news(...)` | 关键词搜索资讯 |
| `get_news(id)` | `client.get_news(id)` | 单篇资讯详情 |
| `list_calendar({})` | `client.list_calendar()` | 财经日历 |

分页字段统一：请求 `cursor`，响应 `data.items` / `data.next_cursor` / `data.has_more`。

## fin-data 的集成层

`sources.py` 把 `jin10_handlers()` 映射成 fin-data 统一数据源接口：

| 统一接口 | 金十 MCP 对应 | 备注 |
|---------|-------------|------|
| `list_dates()` | — | 返回最近 7 天（金十 API 没有按日查询）|
| `list_by_date(date)` | `list_flash(cursor)` 迭代 | 按 `cursor/next_cursor/has_more` 翻页，按 `time` 字段过滤到目标日，早于目标日即提前 `break` |
| `list_by_date_range(start, end)` | `list_flash(cursor)` 迭代 | 跨日过滤，最多 30 页 |
| `search(keyword, limit)` | `search_flash(keyword)` | 截断到 limit |
| `get_latest(limit)` | `list_flash()` 首页 | 不翻页 |
| `get_by_id(id)` | `get_news(id)` | |
| `get_quote(code)` / `get_multiple_quotes([...])` | `get_quote` | 前端未直接用，扩展接口 |

调用失败（token 缺失 / 网络 / 协议错 / 业务 isError）统一用 `_safe()` 包装，返回 `[]` 或 `{"error": "..."}`，不会让 fin-data HTTP 返 500。

## HTTP API

```
GET  /api/v1/sources/jin10/dates
GET  /api/v1/sources/jin10/list?date=YYYY-MM-DD
GET  /api/v1/sources/jin10/search?q=关键词&limit=100
GET  /api/v1/sources/jin10/latest?limit=20
GET  /api/v1/sources/jin10/item/{news_id}
```

## 前端展示

「检索 → 金十数据」使用两列布局：

- **时间**（140px，格式化为 `MM/DD HH:MM`）
- **内容**（完整展示；若条目同时带 title 自动拼成 "标题 · 内容"）

快讯本身没有 `title` 字段（资讯才有），因此不再单列"标题"列。

## 自检 / 排错

```bash
cd /root/.openclaw/extensions/fin-data
python3 jin10_handler.py
```

该脚本会：
1. 自动从项目根 `.env` 加载 `JIN10_MCP_TOKEN`（独立运行不经 deploy.sh 也能用）
2. 打印 endpoint / token 遮罩 / Authorization 头前缀
3. 走一遍 initialize + tools/list + 一次 list_flash
4. 任何一步失败 → 抛 `Jin10MCPError` 带明确提示

常见问题：

| 现象 | 原因 | 解决 |
|------|------|------|
| `401 no bearer token` | Token 空 / 带了外层 Bearer 前缀 / 引号 | 代码已归一化，仍报错则 token 过期 |
| `tool count: 0` + `{"data": {}}` | SSE 响应解析失败 | 老代码的简易 SSE 解析器在 data 跨行/ CRLF / UTF-8 场景破功，新版已修（commit 153eabb） |
| `has_token=True` 但 CLI 调 `import` 后报未配置 | 独立进程没导入 .env | `Jin10MCPClient.__init__` 已自动回退读项目根 `.env` |
| token 含 `;` / 空格 | `.env` 行解析错 | `deploy.sh` 的手写解析器已兼容；也可加 `'...'` 引号包起来 |

## 历史兼容性

旧版 `query_jin10.py` CLI 工具仍然存在，但已不再维护；推荐通过 Python 或 HTTP API 访问。旧版 MCP 回退里用到的 `mcporter` 二进制和 `~/.config/mcporter/config.json` 已**不再需要**。
