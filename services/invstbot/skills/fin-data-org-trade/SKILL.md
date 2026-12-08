---
name: fin-data-org-trade
description: 查询本地金融数据库中的机构买卖/龙虎榜机构席位（eastmoney_org_trade）。当用户问某日机构买卖明细、按股票或上榜原因搜索时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-org-trade（机构买卖）

## 何时使用

- 用户提到 **机构买卖 / 机构净买入 / 龙虎榜机构席位**，并希望：查某日机构买卖明细、搜索某只股票或某类上榜原因的机构买卖数据。

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

- 按日列表：`GET /api/v1/sources/eastmoney_org_trade/list?date=YYYY-MM-DD`
- 关键词搜索：`GET /api/v1/sources/eastmoney_org_trade/search?q=关键词&limit=N`

---

## 步骤

1. 解析日期 → `date`；若有关键词（股票/原因）→ `q`。
2. 调用 list 或 search，用 HTTP 工具请求。
3. 对结果做摘要（日期、净买入、上榜原因等）；无数据时明确告知，禁止编造。
