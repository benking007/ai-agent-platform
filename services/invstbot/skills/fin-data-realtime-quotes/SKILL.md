---
name: fin-data-realtime-quotes
description: 查询实时指数/个股行情（不落库，调腾讯接口）。当用户问「现在多少点」「某只股票当前价格」「大盘怎么样」时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---

# fin-data-realtime-quotes（实时行情）

## 何时使用

- 用户提到 **实时行情 / 现在多少点 / 某只股票当前价格**，例如：
  - 「上证指数现在多少点？」
  - 「帮我看一下 sh600570 最新价和涨跌幅？」
  - 「这几个指数（上证、深证、创业板）当前走势怎么样？」

**相关 skill（ASPD 补充）**：
- 想看 **五档买卖盘口 / 买一价 / 卖一量 / 撮合深度** → `fin-data-aspd-quote-realtime`（通达信 TCP，本接口只 1 档）
- 想看 **盘中分钟级主力资金流** → `fin-data-aspd-moneyflow`

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

### `GET /api/v1/realtime/quotes`

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `symbols` | string | ❌ | 推荐参数；单个或多个腾讯 symbol，逗号分隔，如 `sh600570` |
| `codes` | string | ❌ | `symbols` 的兼容别名 |

示例：单个标的 `?symbols=sh600570`；多个标的 `?symbols=sh000001,sz399001,sh600570`；未指定时使用默认大盘指数组合。

**参数别名（2026-06-16 起）**：`codes=` 也接（与 `symbols=` 等价，向后兼容）。
两者同时给时 `symbols` 优先。仍推荐用 `symbols=` 作为主写法。

常用 symbol：上证指数 sh000001、深证成指 sz399001、创业板指 sz399006、个股如 sh600570。
**港股**：`hk00700`（腾讯）/ `hk02722`（重庆机电）—— 5 位裸码加 `hk` 前缀。

---

## 步骤

1. 解析用户问的指数或个股 → 构造 `symbols` 参数（逗号分隔）。
2. 用 HTTP 工具请求上述 URL。
3. 对返回的报价做简短摘要（名称、最新价、涨跌幅等）；连接失败时提示先启动服务，禁止编造数据。
