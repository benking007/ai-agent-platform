# 金十数据 Fin-data 技能使用指南

## 📦 已集成的技能文件

| 文件 | 说明 |
|------|------|
| `sources.py` | 修改：注册jin10数据源，添加handlers |
| `jin10_handler.py` | 核心MCP客户端封装（支持HTTP备用方案） |
| `query_jin10.py` | CLI查询工具（完整的命令行接口） |
| `api_routes.py` | HTTP API（自动支持jin10数据源） |

---

## 🎯 可用命令

### 1. dates - 查看可用日期
```bash
cd ~/.openclaw/extensions/fin-data
python3 query_jin10.py dates
```
输出：最近7天的日期列表

### 2. list - 按日期列出快讯
```bash
python3 query_jin10.py list 2026-03-29          # 获取今日快讯
python3 query_jin10.py list 2026-03-29 --limit 10   # 限制10条
```

### 3. search - 搜索快讯
```bash
python3 query_jin10.py search 黄金              # 搜索黄金相关快讯
python3 query_jin10.py search 伊朗 --limit 20   # 限制20条
```

### 4. latest - 获取最新快讯
```bash
python3 query_jin10.py latest                   # 默认20条
python3 query_jin10.py latest --limit 50        # 最多50条
```

### 5. quote - 查询实时行情
```bash
# 单个品种
python3 query_jin10.py quote XAUUSD

# 多个品种（逗号分隔）
python3 query_jin10.py quote XAUUSD,XAGUSD,USOIL

# 支持的品种：
# XAUUSD - 现货黄金
# XAGUSD - 现货白银
# USOIL  - WTI原油
# EURUSD - 欧元/美元
# GBPUSD - 英镑/美元
# USDJPY - 美元/日元
# AUDUSD - 澳元/美元
```

### 6. news - 搜索文章（深度分析）
```bash
python3 query_jin10.py news 美联储 --limit 5
```

### 7. article - 获取文章详情
⚠️ 暂时不可用（MCP参数传递限制，修复中）

---

## 🔌 HTTP API接口

fin-data的HTTP API自动支持金十数据源：

### 基础URL
```
http://localhost:8000/api/v1/sources/jin10
```

### 端点

| 端点 | 方法 | 参数 | 说明 |
|------|------|------|------|
| `/dates` | GET | - | 获取可用日期 |
| `/list` | GET | `date` (必填), `limit` (可选) | 按日期查询快讯 |
| `/search` | GET | `q` (关键词), `limit` (默认100) | 搜索快讯 |
| `/latest` | GET | `limit` (默认20) | 获取最新快讯 |
| `/premarket` | GET | `date` (必填) | 盘前快讯 |

**示例**:
```bash
# 查看今日快讯
curl "http://localhost:8000/api/v1/sources/jin10/list?date=$(date +%Y-%m-%d)"

# 搜索"黄金"
curl -G "http://localhost:8000/api/v1/sources/jin10/search" --data-urlencode "q=黄金" --data "limit=10"

# 获取最新快讯
curl "http://localhost:8000/api/v1/sources/jin10/latest?limit=50"

# 查询行情（通过handlers，不通过HTTP API）
# Python: from sources import get_source_handlers; h=get_source_handlers('jin10'); h['get_quote']('XAUUSD')
```

---

## 🐍 Python代码使用

### 方式1: 通过sources API（推荐）
```python
from sources import get_source_handlers

# 获取金十handlers
h = get_source_handlers('jin10')

# 查看日期
dates = h['list_dates']()
print(f"可用日期: {dates}")

# 获取今日快讯
today = dates[0]
flash = h['list_by_date'](today)
print(f"今日快讯{len(flash)}条")

# 搜索快讯
results = h['search']('伊朗', limit=10)
print(f"找到{len(results)}条相关快讯")

# 获取最新快讯
latest = h['get_latest'](50)
print(f"最新50条快讯")

# 查询行情
gold = h['get_quote']('XAUUSD')
print(f"黄金: ${gold['close']} ({gold['ups_percent']}%)")

# 批量查询
quotes = h['get_multiple_quotes'](['XAUUSD', 'XAGUSD', 'USOIL'])
for code, data in quotes.items():
    print(f"{code}: ${data['close']}")
```

### 方式2: 直接使用Jin10MCPClient
```python
from jin10_handler import Jin10MCPClient

client = Jin10MCPClient()

# 所有操作同上
flash = client.list_flash()
gold = client.get_quote('XAUUSD')
```

---

## 📊 输出格式

所有命令输出标准JSON格式，便于管道处理：

```json
{
  "source": "jin10",
  "date": "2026-03-29",
  "count": 20,
  "items": [
    {
      "content": "快讯内容...",
      "title": "",
      "time": "2026-03-29T15:36:58+08:00",
      "url": "https://flash.jin10.com/detail/..."
    }
  ]
}
```

行情输出：
```json
{
  "code": "XAUUSD",
  "name": "现货黄金",
  "close": "4495.41",
  "ups_percent": "2.68",
  "time": "2026-03-28T04:56:59+08:00"
}
```

---

## 🚀 快速测试

```bash
# 测试所有功能
cd ~/.openclaw/extensions/fin-data

# 1. 日期
python3 query_jin10.py dates

# 2. 快讯
python3 query_jin10.py list $(date +%Y-%m-%d) --limit 5

# 3. 搜索
python3 query_jin10.py search 黄金 --limit 3

# 4. 最新
python3 query_jin10.py latest --limit 3

# 5. 行情
python3 query_jin10.py quote XAUUSD
```

---

## ⚠️ 已知限制

1. **article命令** - get_news工具存在参数传递限制，暂时不可用
2. **历史数据** - MCP可能只保留最近几天的快讯
3. **频率限制** - 建议调用间隔≥15秒
4. **品种限制** - 只支持特定代码（见上文列表）

---

## 📝 与其他fin-data技能对比

| 特性 | ths_flash | jin10 (新) |
|------|-----------|------------|
| 数据源 | 同花顺 | 金十数据 |
| 存储方式 | 本地SQLite | 实时MCP调用 |
| 快讯查询 | ✅ | ✅ |
| 文章搜索 | ❌ | ✅ (news命令) |
| 实时行情 | ❌ | ✅ (quote命令) |
| 日期范围 | ✅ | ✅ (通过list_by_date_range) |
| API集成 | ✅ | ✅ |
| CLI工具 | query_ths_flash.py | **query_jin10.py** ✨ |

---

## 🎉 总结

金十数据已作为第7个数据源完整集成到fin-data系统，提供：
- ✅ 6个功能完整的CLI命令（dates, list, search, latest, quote, news）
- ✅ 自动HTTP API支持
- ✅ Python handlers接口
- ✅ 统一的JSON输出格式
- ✅ 轻量级零侵入设计

**立即开始使用**:
```bash
cd ~/.openclaw/extensions/fin-data
python3 query_jin10.py latest --limit 5
```

详细配置见：`~/.openclaw/memory/jin10_quickstart_lightweight.md`
