---
name: fin-data-kline
description: 查询红K线统计与强势股排行。支持按连续红K天数、30日涨幅、红K天数筛选排行榜，支持单只股票红K统计查询，以及全市场红K摘要。适用于用户询问最近哪些股票连红最多、30日最强个股、某只股票近30日红K表现、全市场红K结构时。需本机 fin-data 服务已启动。API 根地址默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-kline（红K线统计）

## 何时使用

当用户有以下类型问题时，优先使用本技能：

- 问 **最近哪些股票连红最多**
- 问 **30日涨幅最强的是哪些股票**
- 问 **红K 天数最多的股票**
- 问 **某只股票最近 30 日红K表现**
- 问 **全市场红K线摘要、涨跌结构、连红分布**

典型问法：

- 「最近连红最多的股票有哪些？」
- 「30日涨幅前 20 的股票给我看一下」
- 「红K 天数大于 20 天的股票有哪些？」
- 「帮我查一下 600519 的红K表现」
- 「整个市场红K摘要怎么样？」

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

### `GET /api/v1/kline/top` — 红K排行榜

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `by` | string | ❌ | consecutive 连红 / change 30日涨幅 / red_days 红K天数 |
| `min_consecutive` | int | ❌ | 筛选连续红K天数下限 |
| `min_red_days` | int | ❌ | 筛选近 30 日红K天数下限 |
| `with_volume` | int | ❌ | 1 只取放量红K；0 或不传则不过滤 |
| `date` | string | ❌ | 日期，格式 YYYY-MM-DD；不传取最新 |
| `limit` | int | ❌ | 返回条数上限，默认 20 |

#### 实际可用示例
- 连红 ≥ 5 天：
  - `GET /api/v1/kline/top?by=consecutive&min_consecutive=5`
- 放量连红榜：
  - `GET /api/v1/kline/top?by=consecutive&with_volume=1`
- 30日涨幅 TOP20：
  - `GET /api/v1/kline/top?by=change&limit=20`
- 红K ≥ 20 天：
  - `GET /api/v1/kline/top?by=red_days&min_red_days=20`

### `GET /api/v1/kline/stock/{code}` — 个股红K查询

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `code` | string | ✅ | path 参数，6 位股票代码，如 `600519` |

用途：查看单只股票最近一次红K统计结果。

### `GET /api/v1/kline/summary` — 全市场摘要

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` | string | ❌ | 日期，格式 YYYY-MM-DD；不传取最新 |

用途：查看全市场红K统计的整体概览。

---

## 已实际验证的响应结构摘要

### `/api/v1/kline/top`
已实际测试可用，返回字段包括：

- `date`
- `order_by`
- `count`
- `total_filtered`
- `items`

`items` 每条记录实际字段包括：

- `id`
- `date`
- `ts_code`
- `code`
- `name`
- `latest_close`
- `latest_pct_chg`
- `consecutive_red_days`
- `red_days_in_period`
- `period_days`
- `period_change_pct`
- `created_at`

### `/api/v1/kline/stock/{code}`
已实际测试可用，返回字段包括：

- `code`
- `count`
- `items`

`items` 中的字段与 `/kline/top` 基本一致。

### `/api/v1/kline/summary`
已实际测试可用，返回字段包括：

- `date`
- `total_stocks`
- `max_consecutive_red`
- `avg_consecutive_red`
- `avg_red_days`
- `avg_change_pct`
- `up_count`
- `down_count`
- `flat_count`
- `streak_3_plus`
- `streak_5_plus`
- `streak_8_plus`
- `max_change_pct`
- `min_change_pct`

---

## 使用步骤

### 场景 A：用户问“最近连红最多的股票有哪些”
1. 调用：`GET /api/v1/kline/top?by=consecutive&min_consecutive=5`
2. 优先输出：
   - 股票代码 / 名称
   - `consecutive_red_days`
   - `latest_pct_chg`
   - `period_change_pct`
3. 可补充：筛选总数 `total_filtered`

### 场景 B：用户问“近 30 日涨幅最强的股票”
1. 调用：`GET /api/v1/kline/top?by=change&limit=N`
2. 优先输出：
   - 股票代码 / 名称
   - `period_change_pct`
   - `consecutive_red_days`
   - `red_days_in_period`
3. 提醒用户：高涨幅不一定意味着当前仍在连红

### 场景 C：用户问“红K 天数 ≥ 20 的股票”
1. 调用：`GET /api/v1/kline/top?by=red_days&min_red_days=20`
2. 优先输出：
   - 股票代码 / 名称
   - `red_days_in_period`
   - `consecutive_red_days`
   - `period_change_pct`

### 场景 D：用户问“某只股票的红K表现”
1. 调用：`GET /api/v1/kline/stock/{code}`
2. 输出该股的：
   - 最新收盘价 `latest_close`
   - 最新涨跌幅 `latest_pct_chg`
   - 连续红K天数 `consecutive_red_days`
   - 近 30 日红K天数 `red_days_in_period`
   - 近 30 日涨幅 `period_change_pct`

### 场景 E：用户问“全市场红K摘要”
1. 调用：`GET /api/v1/kline/summary`
2. 优先输出：
   - 全市场样本数 `total_stocks`
   - 最大连红天数 `max_consecutive_red`
   - 平均连红天数 `avg_consecutive_red`
   - 平均红K天数 `avg_red_days`
   - 上涨 / 下跌 / 平盘数量
   - `streak_3_plus` / `streak_5_plus` / `streak_8_plus`

---

## 输出建议

### 推荐摘要格式 1：连红榜单型
- 日期：YYYY-MM-DD
- 筛选：连续红K ≥ X 天
- Top1：代码 / 名称，连续 X 天，30日涨幅 Y%
- Top2：...
- Top3：...
- 总计符合条件：N 只

### 推荐摘要格式 2：30日强势股型
- 日期：YYYY-MM-DD
- 按 30 日涨幅排序
- Top1：代码 / 名称，30日涨幅 X%，红K天数 Y 天
- Top2：...
- Top3：...

### 推荐摘要格式 3：单股分析型
- 股票：600519
- 最新收盘：xxxx
- 最新涨跌幅：x%
- 连续红K：x 天
- 近30日红K：x / 30 天
- 近30日涨幅：x%

### 推荐摘要格式 4：全市场摘要型
- 市场样本：5499 只
- 最大连红：10 天
- 平均连红：0.8 天
- 平均红K：13.4 天
- 上涨 / 下跌 / 平盘：1056 / 4431 / 12
- 连红 3 天以上：919 只
- 连红 5 天以上：43 只
- 连红 8 天以上：2 只

---

## 注意事项

1. **排行榜与单股结果是统计结果，不等同于交易建议**
   - 红K多、涨幅高，不代表一定继续上涨。

2. **名称字段可能为空**
   - 当前实测部分返回中 `name` 为空，这种情况下可优先展示 `code` 或 `ts_code`。

3. **30日涨幅榜不一定都是当前强趋势**
   - 某些股票 `period_change_pct` 很高，但 `consecutive_red_days` 可能已经为 0。
   - 解读时应同时给出“当前是否仍连红”。

4. **单股查询可能只返回 1 条最新记录**
   - 若 `count=0`，需明确告知未查到该股红K统计数据。

5. **只消费实际返回字段**
   - 不自行补全公司名称、行业等不存在字段。

6. **服务不可用时不要编造结果**
   - 若 404/503/超时，应明确告知“红K统计服务当前不可用”。

---

## 与其他 fin-data 技能的关系

- 若用户问 **实时股价 / 指数点位** → 优先用 `fin-data-realtime-quotes`
- 若用户问 **条件选股 / 技术形态选股** → 优先用 `fin-data-realtime-conditions`
- 若用户问 **市场情绪 / 仓位建议** → 优先用 `fin-data-sentiment`
- 若用户问 **红K统计 / 连红排行 / 30日强势股** → 优先用 `fin-data-kline`

---

## 当前验证状态

- `GET /api/v1/kline/top?by=consecutive&min_consecutive=5` ✅ 已测试
- `GET /api/v1/kline/top?by=change&limit=5` ✅ 已测试
- `GET /api/v1/kline/top?by=red_days&min_red_days=20` ✅ 已测试
- `GET /api/v1/kline/stock/600519` ✅ 已测试
- `GET /api/v1/kline/summary` ✅ 已测试
