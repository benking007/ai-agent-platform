---
name: fin-data-popular
description: 查询本地金融数据库中的人气股/同花顺人气榜（sentiment_popular）。当用户问某日人气 TopN、某股近期人气排名时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-popular（人气股）

## 何时使用

- 用户提到 **人气股 / 人气榜 / 热门股 / 热门股票**，并希望：查看某日人气 TopN 及排名变化、查询某只股票在最近几天的人气排名记录。

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

### `GET /api/v1/sources/sentiment_popular/list`

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` | string | ❌ | 日期，格式 YYYY-MM-DD；不传取最新 |
| `limit` | int | ❌ | 返回条数上限 |

### `GET /api/v1/sources/sentiment_popular/search`

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `q` | string | ✅ | 股票名或代码 |
| `limit` | int | ❌ | 返回条数上限 |

---

## 步骤

1. 解析日期 → `date`；若问某股人气 → `q` 用股票名或代码。
2. 调用 list 或 search，用 HTTP 工具请求。
3. 对结果做摘要（排名、涨跌、rank_diff 等）；无数据时明确告知，禁止编造。
