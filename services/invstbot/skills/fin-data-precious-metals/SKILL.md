---
name: fin-data-precious-metals
description: >-
  查询贵金属实时价格（伦敦金、伦敦银、铂金、钯金、黄金T+D、白银T+D）。当用户问贵金属价格、
  伦敦金/伦敦银、黄金白银行情时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 `http://localhost:8000`，可通过环境变量 `FIN_DATA_BASE_URL` 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-precious-metals（贵金属实时价格）

## 何时使用

- 用户提到 **贵金属价格 / 伦敦金 / 伦敦银 / 黄金白银 / 铂金钯金 / 黄金T+D**，例如：
  - 「伦敦金、伦敦银现在什么价？」
  - 「查一下贵金属行情」
  - 「黄金白银最新价格」

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

### `GET /api/v1/realtime/precious-metals` — 贵金属实时报价

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `products` | string | ❌ | 产品键逗号分隔；不传返回默认 6 种 |

产品键：`hf_XAU` 伦敦金、`hf_XAG` 伦敦银、`hf_XPT` 铂金、`hf_XPD` 钯金、`hf_GC` 纽约黄金、`hf_SI` 纽约白银、`gds_AUTD` 黄金T+D、`gds_AGTD` 白银T+D。

### `GET /api/v1/composite/gold-spread` — 沪金 vs 外盘价差

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `trade_date` | string | ❌ | 交易日，格式 YYYYMMDD；不传取最新 |

返回沪金 AU 主力、伦敦金/COMEX 折算价差、持仓变化，用于看内外盘溢价。

### `GET /api/v1/composite/gold-miner-spread` — 金矿股 vs 金价背离

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `window` | int | ❌ | 统计窗口，默认 90 |

返回黄金现价、金矿股/黄金 ETF 相对强弱与背离等级。

响应含 `success`、`source`（黄金价格网）、`items`（每项含 `name`、`current_price`、`unit`、`change_percent`、`update_time` 等）。

---

## 步骤

1. 判断用户问的是全部贵金属还是某几种 → 需要时构造 `products` 参数（逗号分隔产品键）。
2. 问"内外盘价差 / 沪金溢价"时调 `/api/v1/composite/gold-spread`；问"金矿股有没有跟上金价"时调 `/api/v1/composite/gold-miner-spread`。
3. 用 HTTP 工具请求上述 URL。
4. 对返回的 `items` 做简短摘要（名称、最新价、单位、涨跌幅）；连接失败时提示先启动 fin-data 服务，禁止编造数据。
