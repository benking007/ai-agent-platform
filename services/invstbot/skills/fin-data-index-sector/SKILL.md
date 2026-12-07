---
name: fin-data-index-sector
description: >-
  查询 4 家行业 / 概念指数日行情：申万 SW / 中信 CI / 东财 DC / 同花顺 THS。
  当用户问「申万电子今天涨幅」「中信银行行业走势」「东财 AI 概念指数」
  「同花顺新能源车指数」时使用。**4 家体系互不兼容**，按需选择。数据源：Tushare HTTP。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-index-sector（行业指数 4 家体系）

## 何时使用

- 「申万电子（801080.SI）今天涨幅？」
- 「中信银行（CI005021.WI）4 月日线？」
- 「东财 AI 概念板块（BK0xxx.DC）走势？」
- 「同花顺新能源车指数走势？」

**不适用**：
- 大盘指数行情（上证 / 沪深300 等） → `fin-data-index-quote`
- 行业成分股 → `fin-data-index-component`
- 行业分类树 → `fin-data-index-basic` 的 `/classify`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/sw_daily/rows` — 申万行业指数日行情（sw_daily）
参数（**至少一个**）：`ts_code` / `trade_date` / `start_date` / `end_date`
返回：`items[{ts_code, trade_date, name, open, high, low, close, change, pct_change, vol, amount}]`

### `GET /v1/datasets/ci_daily/rows` — 中信行业指数日行情（ci_daily）
参数同上。返回结构类似。

### `GET /v1/datasets/dc_daily/rows` — 东财概念/行业/地域指数行情（dc_daily）
参数（**至少一个**）：`ts_code` / `trade_date` / `start_date` / `end_date` / `idx_type`(中文枚举：**概念板块** / **行业板块** / **地域板块**)
返回：`items[{ts_code, trade_date, name, close, pct_change, ...}]`

### `GET /v1/datasets/ths_daily/rows` — 同花顺概念/行业指数行情（ths_daily）
参数同 sw / ci。

---

## 4 家体系对比

| 维度 | 申万 SW | 中信 CI | 东财 DC | 同花顺 THS |
|---|---|---|---|---|
| 代码后缀 | `.SI` | `.WI` | `.DC` | `.TI` |
| 一级数 | ~31（SW2021） | ~30 | 概念几百 + 行业 | 概念几百 |
| 主营 | 中证 / Wind | 中金研报 | 东财终端 | 同花顺终端 |
| 概念板块 | 无（纯行业） | 无 | **有**（含 AI / 新能源车 等） | **有** |
| 地域板块 | 无 | 无 | **有**（北京板块 / 长三角等） | 无 |
| 行业指数粒度 | L1/L2/L3 | L1/L2/L3 | 一级行业为主 | 一级 |

**选择建议**：
- 量化研究 / 标准行业分析 → SW（最权威，中证认）
- 中金研报相关 → CI
- 概念炒作 / 题材跟踪 → DC 或 THS（有"AI"、"低空经济"等热点概念）
- 地域投资 → 仅 DC 有

---

## 步骤

1. 确认场景（行业 vs 概念 vs 地域）→ 选体系。
2. 查代码：用 `fin-data-index-basic` 的 `/basic` + `market` 参数定位。
3. 查行情：选对应 `/sector/{sw,ci,dc,ths}`，传 ts_code + 日期范围。
4. 东财概念用 `idx_type=概念板块` 区分；地域用 `idx_type=地域板块`。
5. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 申万电子 4 月日线
curl "http://localhost:8000/v1/datasets/sw_daily/rows?ts_code=801080.SI&start_date=20260401&end_date=20260430"

# 中信银行单日
curl "http://localhost:8000/v1/datasets/ci_daily/rows?ts_code=CI005021.WI&trade_date=20260430"

# 东财所有概念板块当日表现
curl "http://localhost:8000/v1/datasets/dc_daily/rows?trade_date=20260430&idx_type=概念板块"

# 同花顺某指数走势
curl "http://localhost:8000/v1/datasets/ths_daily/rows?ts_code=885000.TI&start_date=20260401"
```
