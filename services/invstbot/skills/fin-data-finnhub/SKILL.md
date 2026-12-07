---
name: fin-data-finnhub
description: 通过 Finnhub API 查询金融数据（股票报价、基本面、新闻等）。使用前需配置环境变量 FINNHUB_API_KEY。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-finnhub 技能

## 何时使用

当用户需要查询基于 Finnhub 的金融数据时，例如：
- 股票实时报价（AAPL、TSLA 等美股）
- 公司基本面（PE、PB、市值等）
- 新闻聚合
- 基本面指标（EPS、ROE 等）

注意：Finnhub 覆盖全球市场（美股为主、部分港股、加密货币等），与 fin-data（A股）互补。

## 前置配置

- 在环境变量 `FINNHUB_API_KEY` 中填入你的 API key。
- 该技能依赖 `requests` 库（标准库通常已包含）。

## API 参考（Finnhub 免费版常见端点）

- 实时报价：`GET https://finnhub.io/api/v1/quote?symbol={symbol}`
- 基本面：`GET https://finnhub.io/api/v1/stock/profile2?symbol={symbol}`
- 新闻（通用）：`GET https://finnhub.io/api/v1/news?category=general`
- 财报：`GET https://finnhub.io/api/v1/stock/financials?symbol={symbol}&freq=quarterly`
- 提示：更多端点见 Finnhub 官方文档（https://finnhub.io/docs/api）

## 步骤

1. 确认用户需要的具体数据（股票代码、信息类型）。
2. 构造对应端点 URL，附带 `token={FINNHUB_API_KEY}`。
3. 使用 HTTP 工具发起 GET 请求，默认超时 10 秒。
4. 解析 JSON 响应，提取关键字段并摘要回复（例如：最新价、涨跌幅、市值、PE 等）；失败时提示检查 API key 或网络。
5. 禁止编造数据。

## 示例用户问法与映射

- "AAPL 现在股价多少" → 调用 `/quote?symbol=AAPL`
- "特斯拉的公司基本面" → 调用 `/stock/profile2?symbol=TSLA`
- "最近市场新闻" → 调用 `/news?category=general`
- "苹果的季度财报" → 调用 `/stock/financials?symbol=AAPL&freq=quarterly`

## 重要提醒

- Finnhub 免费 API 有速率限制（60 calls/min），批量查询需间隔或合并。
- 股票代码需符合 Finnhub 规范（美股大写 ticker，港股如 `0700.HK`，A股如 `000001.SZ` 等）。
- 本技能仅作数据查询，不提供投资建议。