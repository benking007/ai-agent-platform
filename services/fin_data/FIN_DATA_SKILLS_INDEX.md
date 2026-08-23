# 金融数据库技能总览

## 📊 技能统计

**更新时间**: 2026-08-23  
**总技能数**: 11个数据源（原 8 + fin-data-xtick / fin-data-xtick-live / fin-data-us-market）  
**CLI工具数**: 8个（XTick 与美股大盘走 fin-data HTTP，无独立 CLI）  
**API端点**: 8个数据源，每个支持5-8个操作；XTick 另提供 /api/v1/xtick/* 9 端点

---

## 🗂️ 数据源清单

### 1. 同花快讯 (ths_flash)
- **类型**: 快讯
- **数据源**: 同花顺
- **存储**: SQLite
- **CLI**: `query_ths_flash.py`
- **主要功能**: 按日查询、盘前快讯、关键词搜索
- **状态**: ✅ 稳定运行

### 2. 优品题材 (yp_topic)
- **类型**: 题材挖掘 + 个股
- **数据源**: 同花顺优品
- **存储**: SQLite
- **CLI**: `query_yp_topic.py`
- **主要功能**: 按日题材、题材详情、关键词搜索
- **状态**: ✅ 稳定运行

### 3. 选股通全 (xuangubao_pool)
- **类型**: 涨跌池
- **数据源**: 选股宝
- **存储**: SQLite
- **CLI**: `query_xuangubao_pool.py`
- **主要功能**: 7个池子（涨停/炸板/昨涨停/强势股/跌停/新股/次新）
- **状态**: ✅ 稳定运行

### 4. 机构买卖（东财）(eastmoney_org_trade)
- **类型**: 机构席位数据
- **数据源**: 东方财富
- **存储**: SQLite
- **CLI**: `crawl_eastmoney_org_trade.py`
- **主要功能**: 按日机构净买入排名
- **状态**: ✅ 稳定运行

### 5. 情绪异动解读 (emo_mover_interpret)
- **类型**: 盘中异动
- **数据源**: 未知
- **存储**: SQLite
- **CLI**: `crawl_emo_mover_interpret.py`
- **主要功能**: 异动类型+解读
- **状态**: ✅ 稳定运行

### 6. 人气股（同花顺）(sentiment_popular)
- **类型**: 人气排名
- **数据源**: 同花顺
- **存储**: SQLite
- **CLI**: `crawl_sentiment_popular.py`
- **主要功能**: 按日人气股TopN
- **状态**: ✅ 稳定运行

### 7. 金十数据 (jin10) ⭐ NEW
- **类型**: 快讯 + 实时行情 + 文章
- **数据源**: 金十数据平台
- **存储**: MCP实时调用（无持久化）
- **CLI**: `query_jin10.py` (7个命令)
- **主要功能**:
  - 实时快讯（搜索、按日、最新）
  - 实时行情（黄金、白银、原油、外汇）
  - 文章搜索（深度分析）
- **状态**: ✅ 新增完成

### 8. Tushare 金融数据 (tushare_finance) ⭐ NEW
- **类型**: 金融数据库技能 / 实时数据桥接
- **数据源**: Tushare Pro
- **存储**: Skill 文档索引 + 实时 API 调用
- **CLI**: `skillhub install tushare-finance`（已安装到 workspace/skills）
- **主要功能**:
  - A股、港股、美股、基金、期货、债券、宏观数据查询
  - 股票日线、指数日线、财务指标、利润表、股票基本信息
  - 220+ 接口文档索引检索
- **状态**: ✅ 新增完成

### 9. XTick 补充源-落库 (fin-data-xtick) ⭐ NEW
- **类型**: 分钟K + 盘口（落库 + 实时）
- **数据源**: XTick（api.xtick.top，白银档）
- **存储**: MySQL（`market_minute_kline` 1m 分钟K 落库；五档盘口实时读穿不落库）
- **CLI**: `crawl/crawl_xtick.py`（多任务：minute1m / amount / shareholdercount / topholder / topflowholder / sharecapital）
- **主要功能**: 全市场 1 分钟K线落库查询、实时五档盘口、成交统计、股东面（股东数/十大股东/十大流通股东/股本）
- **状态**: ✅ 新增完成（2026-08-23）

### 10. XTick 补充源-实时读穿 (fin-data-xtick-live) ⭐ NEW
- **类型**: 实时行情读穿
- **数据源**: XTick（白银档）
- **存储**: 不落库（`/api/v1/xtick/deep|quote|minute-rt|kline-market|history|indicator`）
- **主要功能**: 实时五档盘口、实时分钟K、实时日K、多周期K线（≤31 天）、五档历史按日、50+ 服务端技术指标（macd/rsi/ema/bbands…）
- **状态**: ✅ 新增完成（2026-08-23）

### 11. 美股大盘聚合 (fin-data-us-market) ⭐ NEW
- **类型**: 美股大盘 / 温度 / 情绪
- **数据源**: 腾讯实时 / Tushare / FRED / CBOE / SSGA / 蛋卷 / 东财 7×24
- **存储**: composite 层聚合（`/api/v1/composite/us-market-board/*` 等 8 端点），缓存落库
- **主要功能**: 美股一览看板、AI 市场回顾、美股温度（估值/200 日线宽度/波动/回撤五因子）、Put-Call 比、信用利差、SPY 持仓、美股情绪与 QDII 风险因子
- **状态**: ✅ 新增完成

---

## 🔢 技能分布统计

### 按类型
| 类型 | 数量 | 数据源 |
|------|------|--------|
| 快讯 | 2 | 同花快讯、金十数据 |
| 行情 | 2 | 金十数据、Tushare |
| 文章 | 1 | 金十数据 |
| 题材 | 1 | 优品题材 |
| 池子 | 1 | 选股通全 |
| 机构 | 1 | 机构买卖（东财） |
| 异动 | 1 | 情绪异动解读 |
| 人气 | 1 | 人气股 |
| 金融数据库 | 1 | Tushare |

### 按存储方式
| 存储方式 | 数量 | 数据源 |
|----------|------|--------|
| SQLite | 6 | ths_flash, yp_topic, xuangubao_pool, eastmoney_org_trade, emo_mover_interpret, sentiment_popular |
| MCP实时 | 1 | jin10 |
| Skill文档索引 + 实时API | 1 | tushare_finance |

### 按功能完整性
| CLI功能 | 数据源数 | 数据源 |
|---------|---------|--------|
| 按日查询 | 8 | 全部 |
| 关键词搜索 | 8 | 全部 |
| 最新数据 | 8 | 全部 |
| 日期列表 | 8 | 全部 |
| 实时行情 | 2 | jin10、tushare_finance |
| 文章详情 | 1 | jin10 |

---

## 🎯 总览对比

### 数据覆盖
| 市场 | 覆盖数据源 | 说明 |
|------|-----------|------|
| A股 | 7个 | ths_flash, yp_topic, xuangubao_pool, eastmoney_org_trade, emo_mover_interpret, sentiment_popular, tushare_finance |
| 全球金融 | 2个 | jin10, tushare_finance |

### 数据时效性
| 时效等级 | 数据源 | 延迟 |
|---------|--------|------|
| 实时秒级 | jin10 (快讯) | < 1分钟 |
| 实时秒级 | jin10 (行情) | < 30秒 |
| 实时调用 | tushare_finance | 取决于 Tushare API |
| 分钟级 | 其他6个 | 1-5分钟 |

### API覆盖度
| API端点 | 支持数 | 说明 |
|---------|--------|------|
| /dates | 8 | 全部支持 |
| /list | 8 | 全部支持 |
| /search | 8 | 全部支持 |
| /latest | 8 | 全部支持 |
| /premarket | 7 | jin10也支持但无精确过滤；tushare_finance 不适用 |
| /quote | 1 | 仅jin10（扩展接口） |
| /stock_daily | 1 | tushare_finance（handlers扩展能力） |

---

## 📈 增长历史

| 日期 | 数据源数 | 新增数据源 | 备注 |
|------|---------|-----------|------|
| 2026-08-23 | 11 | fin-data-xtick / fin-data-xtick-live / fin-data-us-market | XTick 补充源（落库 + 实时读穿）+ 美股大盘聚合 |
| 2026-04-07 | 8 | Tushare 金融数据 | Skillhub 安装并纳入金融数据库索引 |
| 2026-03-29 | 7 | 金十数据 | 轻量化MCP集成 |
| (之前) | 6 | - | 原有fin-data系统 |

---

## 🚀 快速访问

### CLI工具位置
```bash
~/.openclaw/extensions/fin-data/
├── query_jin10.py              # 金十数据 ⭐
├── tushare_handler.py          # Tushare 金融数据桥接 ⭐
├── query_ths_flash.py          # 同花快讯
├── query_yp_topic.py           # 优品题材
├── query_xuangubao_pool.py     # 选股通全
├── crawl_eastmoney_org_trade.py # 机构买卖
├── crawl_emo_mover_interpret.py # 情绪异动
└── crawl_sentiment_popular.py  # 人气股
```

### 统一Python接口
```python
from sources import get_source_handlers

# 获取任意数据源
sources = ['ths_flash', 'yp_topic', 'xuangubao_pool',
           'eastmoney_org_trade', 'emo_mover_interpret',
           'sentiment_popular', 'jin10', 'tushare_finance']

for sid in sources:
    h = get_source_handlers(sid)
    print(f"{sid}: {list(h.keys())}")
```

### HTTP API基础URL
```
http://localhost:8000/api/v1/sources/{source_id}
```
其中 `{source_id}` 为上述任意数据源ID

---

## 📚 文档索引

| 文档 | 位置 | 说明 |
|------|------|------|
| 金十数据使用指南 | `memory/jin10_usage_guide.md` | 完整使用方案 |
| 金十快速开始 | `memory/jin10_quickstart_lightweight.md` | 快速上手 |
| 金十整合总结 | `memory/jin10_lightweight_integration_summary.md` | 技术细节 |
| 金融数据库索引 | `FIN_DATA_SKILLS_INDEX.md` | 本文件 |
| fin-data README | `fin-data/JIN10_README.md` | CLI工具说明 |

---

## 🎉 总结

当前金融数据库系统包含 **8个数据源**，提供：

- ✅ **8个CLI/技能入口**，每个数据源有独立查询能力
- ✅ **统一HTTP API**，RESTful接口，JSON输出
- ✅ **Python抽象层**，sources.py提供统一handlers
- ✅ **覆盖多市场**：A股 + 全球金融 + 宏观经济
- ✅ **多样化数据**：快讯、行情、题材、池子、机构、异动、人气、财务与宏观数据库

**最新添加**: Tushare 金融数据（tushare_finance）- 2026-04-07  
**集成方式**: Skillhub 安装 + fin-data 数据源桥接

---

**文档版本**: v2.1  
**最后更新**: 2026-04-07  
**维护**: OpenClaw Assistant
