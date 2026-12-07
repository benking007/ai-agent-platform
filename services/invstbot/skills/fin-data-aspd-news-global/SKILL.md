---
name: fin-data-aspd-news-global
description: 查询东方财富 7×24 全球财经资讯（np-weblist API），返回最新 N 条新闻的标题 + 摘要 + 时间。**用于替代已下线的财联社快讯 cls.cn**（V3.2 起 cls.cn 旧 API 全面 404）。当用户问「最近全球财经发生了什么」「现在有什么大新闻」「今天财经头条」时使用。fin-data 服务内置防封节流（≥1s/请求）。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-aspd-news-global（东财全球财经资讯 7×24）

## 何时使用

- 用户问 **最近 / 今天 / 现在 全球财经新闻** / **大事 / 头条**
- 想要 7×24 时间轴的滚动资讯（非个股相关）
- **不**用于个股新闻（`fin-data-aspd-stock-news` **未上线 / 不可用**，原标「待 Week 2 上线」；不得假设可加载。个股相关可先用本 skill 按标题/摘要关键词过滤，或用 `fin-data-flash` 盘前快讯）
- **不**用于盘前快讯（用 `fin-data-flash` — 同花顺爬取，是另一类数据）

## API

### `GET /v1/datasets/news/rows`

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `page_size` | int | ❌ | 返回最新 N 条，默认 50，范围 1-200 |

### 返回

```json
{
  "count": 10,
  "records": [
    {
      "title": "广州发布新版国有土地上房屋征收与补偿实施办法",
      "summary": "..."（最多 200 字符），
      "time": "2026-06-05 14:56:01"
    }
  ]
}
```

`summary` 已截断到 200 字符。要全文需要 fetch 原网页，**本接口不做**。

### 错误

| HTTP | error | 含义 |
|---|---|---|
| 503 | `upstream_unavailable` | 东财 np-weblist 失败 |

## 步骤

1. 默认 `page_size=20-50`，给用户看最近的 10-20 条做摘要
2. **不要**把全部 records JSON dump 给用户，按时间倒序挑前 10 条做要点
3. 用户问「最近 X 行业有什么」时，先拉 50 条然后按 title/summary 关键词过滤后展示
4. 如果用户要某只个股相关：**这不是本 skill 的范围**。`fin-data-aspd-stock-news` **未上线 / 不可用**（待 Week 2），不得假设可加载。可先用本 skill 按 title/summary 关键词过滤，或改用 `fin-data-flash`。**若环境提供妙想 MCP 且 `mx_search` 工具存在则可用，否则略过**。

## 限制

- 7×24 滚动条数有上限（200），不能拿历史长时段
- 偶发 503（东财风控 / np-weblist 接口偶发变动）— 报错即可，不要重试无限循环
