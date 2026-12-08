---
name: fin-data-flash
description: 查询本地金融数据库中的同花快讯（ths_flash）。当用户问盘前快讯、某日快讯、按关键词搜快讯时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-flash（同花快讯）

## 何时使用

- 用户提到 **快讯 / 盘前快讯 / 财经快讯 / 同花快讯**，并希望：查某天快讯、查某天盘前快讯、按关键词搜索快讯。

**相关 skill（ASPD 补充）**：
- 想看 **7×24 全球财经资讯**（不是 A 股盘前快讯，而是国际滚动）→ `fin-data-aspd-news-global`（东财 np-weblist，**替代已下线的财联社快讯 cls.cn**）

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

- 按日列表：`GET /api/v1/sources/ths_flash/list?date=YYYY-MM-DD`
- 盘前快讯：`GET /api/v1/sources/ths_flash/premarket?date=YYYY-MM-DD`
- 关键词搜索：`GET /api/v1/sources/ths_flash/search?q=关键词&limit=N`

---

## 步骤

1. 解析日期（今天/昨天/YYYY-MM-DD）→ `date`；若有关键词 → `q`。
2. 按需调用 list / premarket / search，用 HTTP 工具请求上述 URL。
3. 对结果做摘要，不原样 dump 大 JSON；无数据时明确告知，禁止编造。
