---
name: fin-data-emo-mover
description: 查询本地金融数据库中的情绪异动解读（emo_mover_interpret）。当用户问某日异动解读、按股票或关键词搜解读时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-emo-mover（情绪异动解读）

## 何时使用

- 用户提到 **情绪为王 / 异动解读 / 涨停异动解读 / 情绪异动**，并希望：按日期查看当天所有情绪异动解读、按关键词（股票名/代码/板块名/驱动词）搜索相关解读。

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

- 按日列表：`GET /api/v1/sources/emo_mover_interpret/list?date=YYYY-MM-DD`
- 关键词搜索：`GET /api/v1/sources/emo_mover_interpret/search?q=关键词&limit=N`

---

## 步骤

1. 解析日期 → `date`；若有关键词 → `q`。
2. 调用 list 或 search，用 HTTP 工具请求。
3. 对结果做摘要（个股、解读主线、板块标签等）；无数据时明确告知，禁止编造。
