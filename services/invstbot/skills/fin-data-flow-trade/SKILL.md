---
name: fin-data-flow-trade
description: >-
  查询 A 股资金交易特征：大宗交易、龙虎榜每日 / 机构席位、游资交易明细。
  当用户问「茅台某日大宗交易」「龙虎榜上榜原因」「机构净买」「章盟主今天买了什么」
  时使用。数据源：Tushare HTTP。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-flow-trade（A 股·大宗 / 龙虎榜 / 游资）

A 股大宗和龙虎榜已改走开放库 `block_trade`、`top_list`。没有 `trade_date` 查询参数，单日用 `start` 和 `end`。价格和金额是字符串。游资明细仍走 fin-data。指数、港股代码的这两类查询也仍走 fin-data。

## 何时使用

- 「20260430 茅台大宗交易折溢价多少？」
- 「上龙虎榜的股票有哪些？上榜原因？」
- 「20260430 机构席位净买入排行？」
- 「章盟主 / 北京帮 / 拉萨天团最近买了哪些股票？」

**不适用**：
- 两融余额 → `fin-data-flow-margin`
- 沪深港通持股 / 北向 / 南向 → `fin-data-flow-hsgt`
- 本地落库的机构买卖（eastmoney_org_trade） → `fin-data-org-trade`

**相关 skill（ASPD 补充）**：
- 想看 **盘中分钟级**主力 / 大单 / 超大单净流入（不是龙虎榜事后表）→ `fin-data-aspd-moneyflow`（东财 push2，Tushare moneyflow 只有日级粗粒度）

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/block_trade/rows` — A 股大宗交易（block_trade）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, price, vol, amount, buyer, seller}]`
注意：reference 文档里的"大宗交易"实为债券大宗（`bond_blk`）；本端点是 A 股专用。

### `GET /v1/datasets/top_list/rows` — 龙虎榜每日（top_list）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `trade_date` | string | ✅ | 交易日，格式 YYYYMMDD |
| `ts_code` | string | ❌ | A 股代码 |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{ts_code, trade_date, name, close, pct_change, turnover_rate, amount, l_buy, l_sell, net_amount, net_rate, reason, ...}]`
- `reason`：上榜原因（如"日涨幅偏离值达 7%"）
- `l_buy / l_sell`：龙虎榜买 / 卖金额

### `GET /v1/datasets/top_inst/rows` — 龙虎榜机构席位（top_inst）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `trade_date` | string | ✅ | 交易日，格式 YYYYMMDD |
| `ts_code` | string | ❌ | A 股代码 |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{ts_code, trade_date, exalter, side, buy, sell, net_buy, reason}]`
- `side`：0 买方 / 1 卖方
- `exalter`：席位名（"机构专用" / 营业部名）

### `GET /v1/datasets/hm_detail/rows` — 游资交易明细（hm_detail）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `hm_name` | string | ❌ | 游资名 |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, hm_name, hm_orgs(关联营业部), buy_amount, sell_amount, net_amount}]`

---

## 步骤

1. 「上榜原因」 → `/top-list`，按 `trade_date` 取当日全市场。
2. 「机构席位净买」 → `/top-inst` 取后筛 `exalter=机构专用`。
3. 「游资关联」 → `/hm-detail`，按 `hm_name=章盟主` 反查个股。
4. 「大宗交易折价率」 → `/block-trade` 后端用 `price / 当日收盘 - 1` 自算。
5. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 茅台 20260430 大宗交易
curl "http://localhost:8000/v1/datasets/block_trade/rows?ts_code=600519.SH&trade_date=20260430"

# 20260430 龙虎榜全表
curl "http://localhost:8000/v1/datasets/top_list/rows?trade_date=20260430"

# 20260430 机构席位
curl "http://localhost:8000/v1/datasets/top_inst/rows?trade_date=20260430"

# 章盟主最近一周交易
curl "http://localhost:8000/v1/datasets/hm_detail/rows?hm_name=章盟主&start_date=20260424&end_date=20260430"
```
