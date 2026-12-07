---
name: fin-data-industry-valuation
description: >-
  查询 A 股申万行业的成分股级估值快照、全行业 PE/PB 估值排序、个股在所属
  行业内的 PE_TTM/PB 分位。当用户问「半导体行业估值」「申万有色估值
  排名」「某只股票在行业里贵不贵」时使用。数据源：本机 fin-data composite
  API + Tushare daily_basic/index_member_all。需本机 fin-data 服务已启动。
  API 根地址默认 http://localhost:8000，可通过 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-industry-valuation（申万行业成分股级估值）

用于弥补 `industry-dossier` 只有行业指数级 PE/PB 的不足：本技能按申万行业
成分股逐只聚合 `daily_basic`，返回行业 PE_TTM/PB 分布、便宜/偏贵个股和个股行业分位。

## 何时使用

- 「半导体行业现在估值多少？」
- 「申万有色金属估值中位数？」
- 「A 股一级行业 PE 排序」
- 「兴业银锡在有色行业里贵不贵？」
- 「某股 PE/PB 在行业中处于什么分位？」

不适用：
- 只看行业指数涨跌、成交额、指数 PE/PB → `fin-data-index-sector` 或 `fin-data-dossier`
- 查行业成分股名单但不算估值 → `fin-data-index-component`
- 查单股 PE/PB 原始值 → `fin-data-stock-daily-basic`

## API

Base 默认：`http://localhost:8000`

### `GET /api/v1/composite/industry-valuation`

单行业估值聚合。

参数：

| 参数 | 必填 | 说明 |
|---|---:|---|
| `ind` | 与 `keyword` 二选一 | 申万行业代码，如 `801050.SI`；可省略 `.SI` |
| `keyword` | 与 `ind` 二选一 | 行业关键词，如 `半导体`、`有色金属` |
| `date` | 否 | 交易日，`YYYYMMDD` 或 `YYYY-MM-DD`；默认最近有 `daily_basic` 的交易日 |
| `level` | 否 | `L1` / `L2` / `L3`，默认 `L1` |

返回：

- `industry`：行业代码、名称、层级、成分股数量
- `valuation.pe_ttm`：`median` / `mean` / `p25` / `p75` / `min` / `max` / `count`
- `valuation.pb`：同上
- `valuation.total_mv`：行业成分股总市值合计与中位数
- `top5_cheapest` / `top5_dearest`：按 PE_TTM 排序的最便宜/最贵 5 只

示例：

```bash
curl "http://localhost:8000/api/v1/composite/industry-valuation?ind=801050.SI"
curl "http://localhost:8000/api/v1/composite/industry-valuation?keyword=半导体&level=L2"
```

### `GET /api/v1/composite/industry-valuation/rank`

个股在所属申万一级行业中的估值分位。

参数：

| 参数 | 必填 | 说明 |
|---|---:|---|
| `ts_code` | 是 | A 股代码，如 `000426.SZ`；也支持 `000426` 自动补后缀 |
| `date` | 否 | 交易日，默认最近有 `daily_basic` 的交易日 |

返回：

- `stock`：股票代码与名称
- `sector`：申万 L1/L2/L3 归属
- `rank_level`：当前固定为 `L1`
- `pe_ttm` / `pb`：该股指标
- `pe_percentile` / `pb_percentile`：0=行业最便宜，100=行业最贵
- `interpretation`：中文估值解释

示例：

```bash
curl "http://localhost:8000/api/v1/composite/industry-valuation/rank?ts_code=000426.SZ"
```

### `GET /api/v1/composite/industry-valuation/summary`

全申万行业估值速览，按 `pe_median` 升序排序。

参数：

| 参数 | 必填 | 说明 |
|---|---:|---|
| `date` | 否 | 交易日，默认最近有 `daily_basic` 的交易日 |
| `level` | 否 | `L1` / `L2` / `L3`，默认 `L1` |

返回：

- `sectors[]`：每个行业的成分股数、PE/PB 中位数、PE 四分位和最便宜/最贵个股
- `pe_range`：全行业 PE 中位数范围
- `sorted_by`：固定为 `pe_median_asc`

示例：

```bash
curl "http://localhost:8000/api/v1/composite/industry-valuation/summary"
```

## 使用步骤

1. 用户问单个行业估值：优先用 `ind`；只有行业名时用 `keyword`。
2. 用户问某股贵不贵：用 `/rank?ts_code=...`，解释 `pe_percentile` 与 `pb_percentile`。
3. 用户问全市场行业估值高低：用 `/summary`，读取 `sectors` 前后几项。
4. 上游返回 503 或 token 错误时，按原文说明数据不可用，禁止编造估值。

## 口径

- PE_TTM/PB 只统计正值，空值、0 和负值不参与分布。
- 最便宜/最贵列表按 PE_TTM 排序。
- `rank` 默认使用申万 L1 行业分位，同时返回 L1/L2/L3 归属供用户判断口径。
- `daily_basic` 全市场数据进程内缓存 60 秒，申万成分股缓存 5 分钟。
