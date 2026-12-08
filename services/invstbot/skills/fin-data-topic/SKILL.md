---
name: fin-data-topic
description: 查询本地金融数据库中的优品题材（yp_topic）。当用户问某日题材、板块逻辑、代表股、按关键词搜题材时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-topic（优品题材）

## 何时使用

- 用户提到 **优品题材 / 题材 / 板块逻辑 / 板块驱动**，并希望：看某日全部题材及代表个股、搜索包含某关键词的题材。

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

- 按日题材：`GET /api/v1/sources/yp_topic/list?date=YYYY-MM-DD`
- 关键词搜索：`GET /api/v1/sources/yp_topic/search?q=关键词&limit=N`

---

## 步骤

1. 解析日期 → `date`；若有关键词 → `q`。
2. 调用 list 或 search，用 HTTP 工具请求。
3. 对结果做摘要（题材名、驱动逻辑、代表股等）；无数据时明确告知，禁止编造。
