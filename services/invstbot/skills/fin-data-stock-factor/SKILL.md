---
name: fin-data-stock-factor
description: >-
  查询 A 股技术面因子：常规版（股票技术指标 MACD/KDJ/RSI/BOLL 等）+ 专业版
  （含静态前复权 OHLC、可作为日复权行情的替代）。当用户问「茅台 MACD 金叉」
  「KDJ 超买区」「BOLL 上轨」「需要前复权日线但 pro_bar 不能 HTTP 调」时使用。
  数据源：Tushare HTTP。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-stock-factor（A 股·技术面因子 + 静态前复权）

## 何时使用

- 「茅台最近 MACD 金叉了吗？」
- 「20260430 KDJ 超买（K>80）的股票有哪些？」
- 「BOLL 上轨突破？」
- 「TRIX / DMI / OBV / WR / CCI / RSI 等指标」
- 「**需要日级前复权的 OHLC，但 pro_bar 不支持 HTTP**」 → 用 `factor-pro`

**不适用**：
- 简单 K 线（不复权）→ `fin-data-stock-quote`（B1）
- 复权周 / 月线 → `fin-data-stock-quote`
- PE/PB/换手 → `fin-data-stock-daily-basic`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/stk_factor/rows` — 股票技术面因子（stk_factor）
参数（**至少一个**）：`ts_code` / `trade_date` / `start_date` / `end_date` / `limit`(≤6000)
返回字段（实测）：
- 行情：`open / high / low / close / pre_close / change / pct_change / vol / amount`
- 复权：`adj_factor` + 前复权 OHLC（`open_qfq / high_qfq / low_qfq / close_qfq / pre_close_qfq`）+ 后复权 OHLC（`open_hfq / ... / pre_close_hfq`）
- 技术指标（**无 `_bfq` 后缀**）：`macd_dif / macd_dea / macd / kdj_k / kdj_d / kdj_j / rsi_6 / rsi_12 / rsi_24 / boll_upper / boll_mid / boll_lower / cci`

**关键**：`stk_factor` 标准版**直接含前后复权 OHLC**，可作为「A 股日复权行情」的现成替代（解决 `pro_bar` HTTP 不可调问题），不必非要专业版。

### `GET /v1/datasets/stk_factor_pro/rows` — 技术因子专业版（stk_factor_pro）
参数同上。
专业版相比标准版：字段更全（含 ASI / ATR / BBI / BIAS / BRAR / CR / DFMA / DMI / EMA / EXPMA / MASS / MFI / MTM / OBV / PSY / ROC / TAQ / TRIX / VR / WR / XSII 等），三套复权（`_bfq` / `_qfq` / `_hfq`）齐全。
权限：5000 积分起。仅在标准版字段不够用时再用 pro。

---

## 步骤

1. **常见 MACD/KDJ/RSI/BOLL 查询**或**A 股前复权日线** → 都用 `/quote/factor`（标准版已含 OHLC 三套复权）。
2. 需要 ASI / ATR / OBV / TRIX / DMI 等专业指标 → `/quote/factor-pro`。
3. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 茅台 4 月 MACD/KDJ
curl "http://localhost:8000/v1/datasets/stk_factor/rows?ts_code=600519.SH&start_date=20260401&end_date=20260430"

# 茅台前复权 OHLC（pro_bar 替代）
curl "http://localhost:8000/v1/datasets/stk_factor_pro/rows?ts_code=600519.SH&start_date=20260401&end_date=20260430"

# 单日全市场技术因子（取部分字段）
curl "http://localhost:8000/v1/datasets/stk_factor/rows?trade_date=20260430&limit=6000"
```

---

## 设计提示

- 后缀 `_bfq` (Before Fuquan, 不复权) / `_qfq` (Qian Fuquan, 前复权) / `_hfq` (Hou Fuquan, 后复权)。
- 量化策略多用 `_qfq` 计算指标（避免除权除息引入的虚假信号）。
- `factor-pro` 数据量比 `factor` 大约 3x（三套复权），按需取 `fields` 控制带宽。
