---
name: fin-data-stock-limit
description: >-
  查询 A 股涨跌停族数据：每日涨跌停价格、涨跌停 / 炸板列表、连板天梯、
  最强板块统计、同花顺涨跌停榜单。当用户问「20260430 涨停几家」「连板梯队」
  「最强热点板块」「同花顺连板池」「茅台今天涨跌停价多少」时使用。
  数据源：Tushare HTTP。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-stock-limit（A 股·涨跌停 / 连板 / 板块榜单）

涨跌停价格、涨跌停列表、连板、最强板块和同花顺榜单已改走开放库 `stk_limit`、`limit_list_d`、`limit_step`、`limit_cpt_list`、`limit_list_ths`。价格是小数字符串。列表里的状态列是 `limit`（样本值为 U），不是查询参数 `limit_type`。同花顺的市场列是 `market_type`。`/limit/list` 没有 `exchange` 列，请求里带了 `exchange` 仍走 fin-data。

## 何时使用

- 「20260430 涨停股有多少？分布在哪个板？」
- 「最近一周连板梯队是怎样的？4 板 / 5 板有谁？」
- 「最强板块是什么？涨停股最多的题材？」
- 「同花顺今天的连板池 / 涨停池 / 炸板池有哪些？」
- 「茅台今天的涨跌停价格？」

**不适用**：
- 估值 / 换手 → `fin-data-stock-daily-basic`
- 集合竞价 → `fin-data-stock-auction-cyq`
- 技术因子（MACD/KDJ） → `fin-data-stock-factor`
- 本地落库的涨停池数据 → `fin-data-pool`（xuangubao_pool）

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/stk_limit/rows` — 每日涨跌停价（stk_limit）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, pre_close, up_limit, down_limit}]`

### `GET /v1/datasets/limit_list_d/rows` — 涨跌停 / 炸板列表（limit_list_d）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit_type` | string | ❌ | U 涨 / D 跌 / Z 炸 |
| `exchange` | string | ❌ | SH / SZ / BJ |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, name, close, pct_chg, amount, limit, fd_amount, first_time, last_time, open_times, up_stat, limit_times}]`
注：`exchange` 是 SH/SZ/BJ（两位字母），与 `stock_basic` 的 SSE/SZSE/BSE 不同。

### `GET /v1/datasets/limit_step/rows` — 涨停连板天梯（limit_step）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `nums` | string | ❌ | 连板次数，支持 `2,3` 逗号串 |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, name, nums, ...}]`

### `GET /v1/datasets/limit_cpt_list/rows` — 涨停最强板块统计（limit_cpt_list）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 板块代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, name, days, up_stat, cons_nums, up_nums}]`

### `GET /v1/datasets/limit_list_ths/rows` — 同花顺涨跌停榜单（limit_list_ths）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit_type` | string | ❌ | 涨停池 / 连板池 / 冲刺涨停 / 炸板池 / 跌停池 |
| `market` | string | ❌ | HS / GEM / STAR |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{trade_date, ts_code, name, price, pct_chg, ...tag}]`

---

## 步骤

1. 解析用户问的是「价格」「单日榜单」「连板梯队」「板块」「同花顺池」→ 选对应端点。
2. 涨跌停三状态：U（涨停）/ D（跌停）/ Z（炸板）。
3. 同花顺榜单的 `limit_type` 是中文字符串，原样传。
4. **板块** 用 `/limit/cpt`；**个股** 用 `/limit/list`、`/limit/step`、`/limit/ths`。
5. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 茅台 20260430 涨跌停价
curl "http://localhost:8000/v1/datasets/stk_limit/rows?ts_code=600519.SH&trade_date=20260430"

# 20260430 沪市涨停股
curl "http://localhost:8000/v1/datasets/limit_list_d/rows?trade_date=20260430&limit_type=U&exchange=SH"

# 最近一周 4-5 连板梯队
curl "http://localhost:8000/v1/datasets/limit_step/rows?start_date=20260424&end_date=20260430&nums=4,5"

# 20260430 最强板块
curl "http://localhost:8000/v1/datasets/limit_cpt_list/rows?trade_date=20260430"

# 同花顺连板池
curl "http://localhost:8000/v1/datasets/limit_list_ths/rows?trade_date=20260430&limit_type=连板池"
```
