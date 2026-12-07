---
name: fin-data-spot-gold
description: >-
  查询上海黄金交易所现货合约信息、**盘中实时**与日行情（Au99.99 / Au99.95 / iAu99.99 / Pt99.95 等）。
  当用户问「上金所黄金现货」「Au99.99 当前价格」「Au99.99 实时」「黄金现货合约规格」「现货黄金日 K」时使用。
  数据源：**盘中走东方财富 push2（免 key）**，日线走 Tushare。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-spot-gold（上海黄金现货）

## 何时使用

用户提到 **上金所 / 上海黄金交易所 / 黄金现货 / Au99.99 / Au99.95 / iAu99.99 / Pt99.95 合约**，例如：
- 「Au99.99 现在多少钱」「Au99.99 实时价」 ← 走 `realtime/sge`
- 「上金所有哪些现货合约？最小变动价位是多少？」 ← 走 `tushare/spot/gold/basic`
- 「Au99.99 4 月行情」「Au99.99 近 30 日 K 线」 ← 走 `tushare/spot/gold/daily`

**不适用**：
- 黄金 ETF（用 `fin-data-etf-quote`）
- 国际盘 / 伦敦金 实时（用 `fin-data-precious-metals` 的 `hf_XAU`）
- 黄金 T+D（在 `fin-data-precious-metals` 里以 `gds_AUTD` 暴露）

---

## API（Base 默认 http://localhost:8000）

### `GET /api/v1/realtime/sge` — **上金所现货实时报价**（盘中秒级）⭐ 推荐

数据源：东方财富 push2.eastmoney.com（免 key）。
盘后返回最后一次盘中价。push2 nginx LB 偶发 502，内置 6 次重试 + 1.5s TTL 缓存。

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `products` | string | ❌ | 合约 ts_code，逗号分隔；空值返回默认 4 种 (`AU9999, AU9995, iAu995, PT9995`) |

可选合约清单见 `GET /v1/datasets/sge_basic/rows`。

**返回**（结构与 `realtime/precious-metals` 同）：
```json
{
  "success": true,
  "source": "eastmoney/push2 ulist.np (SGE)",
  "items": [{
    "ts_code": "AU9999", "name": "黄金9999", "unit": "元/克",
    "current_price": 890.90, "open_price": 915.00,
    "change": -24.10, "change_percent": -2.70,
    "update_time": "14:05:05", "date": "2026-06-11"
  }],
  "total_products": 1
}
```

**字段限制**：批量端点 `ulist.np` 只有 `current_price / open_price / change / change_percent`，**无 high/low/last_close**——更全字段时用日线 `sge_daily`（前一日收盘）。

**已知问题**：push2 LB 当前稳定性 ~60-80%。失败时 items 为空 + `failed_products` 列出全部代码——caller 可隔 2-3 秒重试。

### `GET /v1/datasets/sge_basic/rows` — 列出可查合约清单

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `_none` | - | ❌ | 无参数 |

返回 9 种 SGE 现货合约（`AU9999/AU9995/AU100G/iAu999/iAu9999/iAu995/PT9995/Ag9999/Ag999`），每条含 `ts_code/name/unit/type/secid`。

### `GET /v1/datasets/sge_basic/rows` — 现货合约基础信息（sge_basic）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 合约代码，可逗号分隔多只；留空返回全部 |
| `limit` | int | ❌ | 返回条数上限，≤100 |
返回：`items[{ts_code, ts_name, trade_type, t_unit(交易单位克/手), p_unit(报价单位), min_change(最小变动价位), price_limit(每日波幅限制), min_vol, max_vol, trade_mode, ...}]`

### `GET /v1/datasets/sge_daily/rows` — 现货**日线**（sge_daily，T+1）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 合约代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限，≤2000 |
返回：`items[{ts_code, trade_date, open, high, low, close, price_avg(加权均价 元/克), change, pct_change, vol, ...}]`
**注意**：仅收盘后更新，**不**能拿盘中价 — 盘中实时请走 `/api/v1/realtime/sge`。

---

## 步骤

1. **盘中查实时** → `realtime/sge`（默认就是 Au9999 / Au9995 / iAu995 / Pt9995）
2. **历史查日线** → `tushare/spot/gold/daily` (`sge_daily`)
3. 不熟悉合约名时先调 `/basic` 看现货品种清单
4. 单位：所有黄金现货是 **元/克**；白银是 **元/千克**
5. 上游 503 或 `success=false` 时直说"上游不可用"或"东财 push2 暂时抖动"，**禁止编造数据**
