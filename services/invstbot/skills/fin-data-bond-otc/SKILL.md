---
name: fin-data-bond-otc
description: >-
  查询债券回购日行情 + 柜台流通式债券双边报价 / 最优报价。当用户问「DR007」
  「7 天回购利率」「债券柜台报价」「工行债券报价」时使用。**注意柜台债券接口
  名是 bc_otcqt / bc_bestotcqt（不是 bond_otc_*）**。数据源：Tushare HTTP。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-bond-otc（债券回购 + 柜台债券）

## 何时使用

- 「DR007 / R007 / GC001 / GC007 当日加权回购利率？」
- 「质押式回购最近一个月走势？」
- 「某债券在工行 / 建行的柜台报价？」
- 「某债券的最优买卖报价（spread）？」

**不适用**：
- 国债收益率曲线 → `fin-data-rate-bond`
- Shibor / LPR → `fin-data-rate-money`
- 可转债 → `fin-data-cb`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/repo_daily/rows` — 债券回购日行情（repo_daily）
参数（**至少一个**）：`ts_code` / `trade_date` / `start_date` / `end_date`
返回：`items[{ts_code, trade_date, open, high, low, close, weighted_rate, vol, amount}]`
- `weighted_rate`：加权平均利率（最常用）

常见 ts_code：
| 代码 | 含义 | 期限 |
|---|---|---|
| `204001.SH` | GC001 | 1 天（沪）|
| `204007.SH` | GC007 | 7 天 |
| `131800.SZ` | R001 / R-001 | 1 天（深）|
| `131810.SZ` | R007 | 7 天（深）|

注：DR007（存款类机构 7 天）一般在 Shibor 下查（参见 `fin-data-rate-money`）。

### `GET /v1/datasets/bc_otcqt/rows` — 柜台流通式债券报价（**bc_otcqt**）
参数（**至少一个**）：`trade_date` / `start_date` / `end_date` / `ts_code` / `bank`(报价机构)
返回：各报价机构（工行 / 建行 / 农行 / 中行等）的双边买卖报价。

### `GET /v1/datasets/bc_bestotcqt/rows` — 柜台流通式债券最优报价（**bc_bestotcqt**）
参数（**至少一个**）：`trade_date` / `start_date` / `end_date` / `ts_code`
返回：各债券当日全市场的**最优买价 / 最优卖价**。

---

## ⚠️ 命名陷阱

Tushare 的柜台债券接口前缀是 **`bc_`** 而非 `bond_otc_*`：
- 我们的路由：`/bond/otc-quote` → tushare api `bc_otcqt`
- 我们的路由：`/bond/otc-best-quote` → tushare api `bc_bestotcqt`

如果直接看 Tushare 文档可能会以为是 `bond_otc_quote` / `bond_otc_quote_best`。

---

## 步骤

1. 「回购利率」 → `/repo?ts_code=204007.SH&trade_date=YYYYMMDD`，取 `weighted_rate`。
2. 「回购走势」 → `/repo?ts_code=204001.SH&start_date=YYYYMMDD&end_date=YYYYMMDD`。
3. 「柜台多家报价」 → `/otc-quote?trade_date=YYYYMMDD&ts_code=XXX.IB`。
4. 「最优报价（spread 分析）」 → `/otc-best-quote?ts_code=XXX.IB`。
5. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# GC001 4 月回购利率走势
curl "http://localhost:8000/v1/datasets/repo_daily/rows?ts_code=204001.SH&start_date=20260401&end_date=20260430"

# 全市场某日回购加权
curl "http://localhost:8000/v1/datasets/repo_daily/rows?trade_date=20260430&limit=20"

# 工行柜台债券报价
curl "http://localhost:8000/v1/datasets/bc_otcqt/rows?trade_date=20260430&bank=工商银行"

# 单只债券所有机构报价
curl "http://localhost:8000/v1/datasets/bc_otcqt/rows?ts_code=019700.IB&trade_date=20260430"

# 单日全市场最优报价
curl "http://localhost:8000/v1/datasets/bc_bestotcqt/rows?trade_date=20260430"
```
