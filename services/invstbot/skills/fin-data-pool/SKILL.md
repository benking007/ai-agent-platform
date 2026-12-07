---
name: fin-data-pool
description: 查询本地金融数据库中的选股通全池子（xuangubao_pool）。当用户问昨日涨停、炸板、强势股、跌停、新股次新、按池类型+日期看列表或按关键词搜时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-pool（选股通全/涨停池）

## 何时使用

- 用户提到 **选股通全 / 涨停池 / 炸板 / 昨日涨停 / 强势股 / 跌停 / 新股 / 次新**，并希望：按日期+池类型看池子列表、按关键词搜索池子中的股票或上榜理由。

---

## 池类型（pool_name）

- `limit_up` 涨停 / `limit_up_broken` 炸板 / `yesterday_limit_up` 昨日涨停 / `super_stock` 强势股 / `limit_down` 跌停 / `new_stock` 新股 / `nearly_new` 次新

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

### `GET /api/v1/sources/xuangubao_pool/list`

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` | string | ❌ | 日期，格式 YYYY-MM-DD；不传取最新 |
| `pool_name` | string | ❌ | 池类型；不传返回当日全部池 |
| `limit` | int | ❌ | 返回条数上限 |

### `GET /api/v1/sources/xuangubao_pool/search`

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `q` | string | ✅ | 搜索关键词 |
| `limit` | int | ❌ | 返回条数上限 |

---

## 步骤

1. 解析日期 → `date`；若指定池类型 → `pool_name`；若有关键词 → `q`。
2. 调用 list 或 search，用 HTTP 工具请求。
3. 对结果做摘要；无数据时明确告知，禁止编造。
