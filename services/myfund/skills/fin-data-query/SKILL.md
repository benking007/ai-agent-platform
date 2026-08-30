---
name: fin-data-query
description: 金融数据库（A股本地库）查询的兼容入口。建议优先使用以下细分技能：fin-data-index（泛化问法导引）、fin-data-flash（快讯）、fin-data-topic（题材）、fin-data-pool（涨停池）、fin-data-org-trade（机构买卖）、fin-data-emo-mover（情绪异动）、fin-data-popular（人气股）、fin-data-realtime-quotes（实时行情）、fin-data-realtime-conditions（实时条件选股）、fin-data-sentiment（市场情绪分析）、fin-data-kline（红K线统计）、fin-data-industry-leaders（行业龙头池）、fin-data-paper-trade（策略模拟盘）。**美股/港股/全球证券请用 fin-data-finnhub**，不在本入口范围内。数据服务位于 extensions/fin-data。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---

# fin-data-query（兼容入口）

## 何时使用本入口

- 当**未配置或未加载**上述细分技能时，可将本技能作为兜底：根据用户问题类型，自行调用对应 API 并遵循各子技能的语义。
- 若系统已加载 **fin-data-index** 或各 **fin-data-*** 技能，应**优先使用子技能**，本入口仅作兼容保留。
- **美股、港股（.HK）、美股新闻/财报**：勿走本技能与 `localhost:8000` API，应加载 **fin-data-finnhub**（见 `memory_projects/fin_data/finnhub_skill.md`）。

---

## 子能力与 API 对应关系（速查）

| 能力 | 数据源/接口 | 主要 path |
|------|-------------|-----------|
| 快讯 | ths_flash | /api/v1/sources/ths_flash/list、premarket、search |
| 题材 | yp_topic | /api/v1/sources/yp_topic/list、search |
| 选股通全/涨停池 | xuangubao_pool | /api/v1/sources/xuangubao_pool/list、search（可选 pool_name） |
| 机构买卖 | eastmoney_org_trade | /api/v1/sources/eastmoney_org_trade/list、search |
| 情绪异动解读 | emo_mover_interpret | /api/v1/sources/emo_mover_interpret/list、search |
| 人气股 | sentiment_popular | /api/v1/sources/sentiment_popular/list、search |
| 实时行情 | realtime | /api/v1/realtime/quotes?symbols=... |
| 实时条件选股 | realtime | /api/v1/realtime/conditions?strategy=... 或 q=... |
| 市场情绪分析 | sentiment | /api/v1/sentiment/analysis、advice、factors、market、report/latest |
| 红K线统计 | kline | /api/v1/kline/top、/api/v1/kline/stock/{code}、/api/v1/kline/summary、/api/v1/kline/dates |
| 行业龙头池 ⭐ NEW | industry-leaders | /api/v1/industry-leaders/categories、/leaders、/by-stock/{code}、/leaders/diff、/leaders/{id}/history、/auto-pool/suggest、/backtest/consensus、/export、/import |
| 策略模拟盘 ⭐ NEW | paper-trade | /api/v1/paper-trade/overview、/calendar、/runs、/runs/execute、/runs/close-due、/positions、/positions/refresh、/trades |
| Tushare 专用子路由 | tushare_finance | /api/v1/sources/tushare_finance/stock-info、stock-daily、index-daily、income、financial-indicator |
| 策略观察池 | strategies | /api/v1/strategies、org_consensus、popular_org、topic_leaders、emo_strength、flash_driven、industry_leader_consensus ⭐ NEW |

### 通用 sources 兼容端点

以下为数据源统一包装层，新增 source 后不用改路由：

- `GET /api/v1/sources/{source_id}/dates`
- `GET /api/v1/sources/{source_id}/search?q=<关键词>&limit=100`
- `GET /api/v1/sources/{source_id}/list?date=YYYY-MM-DD`
- `GET /api/v1/sources/{source_id}/premarket?date=YYYY-MM-DD`
- `GET /api/v1/sources/{source_id}/latest?limit=20`
- `GET /api/v1/sources/{source_id}/item/{item_id}`

旧 Tushare 包装端点 `GET /api/v1/sources/tushare_finance/stock-daily`、`GET /api/v1/sources/tushare_finance/index-daily`、`GET /api/v1/sources/tushare_finance/income`、`GET /api/v1/sources/tushare_finance/financial-indicator` 仅作兼容保留；新调用优先走 `fin-data-stock-quote`、`fin-data-index-quote`、`fin-data-fina-statement`、`fin-data-fina-indicator`。

---

## 前置条件

- 数据服务已启动：在 `extensions/fin-data` 下执行  
  `python3 -m uvicorn query_api:app --host 0.0.0.0 --port 8000`  
- 所有请求发往配置中的 API 根地址（默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置），禁止编造数据。
