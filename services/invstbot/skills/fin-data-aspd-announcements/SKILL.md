---
name: fin-data-aspd-announcements
description: 查询 A 股个股巨潮公告列表（标题 / 类型 / 日期 / 详情 URL）。数据源 cninfo.com.cn `hisAnnouncement` 接口（免 key），按股票真实 orgId 查询（首次拉一次官方映射表后模块级缓存）。**Tushare 公告接口 `anns_d` 是按日期批量、本接口按个股**——查个股近期公告用本 skill 更省请求。当用户问「茅台最近哪些公告」「688017 业绩说明会」「按标题关键词搜某股公告」时使用。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-aspd-announcements（A 股巨潮公告，按个股）

## 何时使用

- 用户问 **某股最近 N 篇公告 / 公告类型分布**
- 用户问 **某股按关键词找公告**（"持续督导"、"业绩预告"、"股权激励"）
- 用户要 **按日期区间** 看公告（最近半年 / 某月）
- **不**用于按日期翻全市场公告（用 Tushare `fin-data-stock-company` 的 anns_d）
- **不**用于下载公告 PDF 全文（返回 `adjunct_url` 是相对路径，目前不内置下载缓存）

## API

### `GET /v1/datasets/anns_d/rows`

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `code` | string | ✅ | A 股代码 6 位 |
| `page_size` | int | ❌ | 每页条数，默认 30，范围 1-100 |
| `page_num` | int | ❌ | 页码，默认 1，范围 1-50 |
| `se_date` | string | ❌ | 日期区间 `YYYY-MM-DD~YYYY-MM-DD`，空 = 不限 |
| `search_key` | string | ❌ | 标题关键词，空 = 不过滤 |

### 返回

```json
{
  "code": "688017",
  "page_size": 10,
  "page_num": 1,
  "count": 10,
  "records": [
    {
      "title": "中信证券…2025年度持续督导跟踪报告",
      "type": "",
      "date": "2026-05-19",
      "anno_id": "1226234567",
      "url": "https://www.cninfo.com.cn/new/disclosure/detail?annoId=1226234567",
      "adjunct_url": "finalpage/2026-05-19/1226234567.PDF"
    }
  ]
}
```

`type` 字段上游有时缺失，正常情况下为空字符串。`adjunct_url` 是 cninfo 相对路径（如有 PDF），caller 自行拼绝对 URL 前缀。

### 错误

| HTTP | error | 含义 |
|---|---|---|
| 400 | `bad_code` | code 不是 6 位数字 |
| 503 | `upstream_unavailable` | cninfo 接口失败 |

## 关于 orgId 映射

巨潮要求按股票真实 orgId 查公告（**不是**统一 `gssx0{code}` 格式）。fin-data 服务：
- 首次调用拉一次官方映射表（~600 KB / 6200 只）模块级缓存
- 后续 O(1) 查 orgId
- 映射拉失败时降级到老格式 hardcoded（覆盖率约 60%，主要是 60xxxx 老股）

旧版 a-stock-data #19 就是硬编码导致 601xxx 段大量公告查不到，现在已修复。

## 步骤

1. 解析用户给的股票代码（6 位）
2. 用户问"最近"→ `page_size=10~20`；问"全量"→ 分页拉直到 `count < page_size`
3. 用户问"关键词"→ 传 `search_key=...`（巨潮服务端做关键词高亮匹配）
4. 用户问"某月 / 区间"→ 传 `se_date=2026-04-01~2026-04-30`
5. 给用户展示时按时间倒序挑前 10-15 条，**不要**把全部 records dump
6. 用户要 PDF 全文 → 拼接 `https://static.cninfo.com.cn/<adjunct_url>` 给链接（目前 fin-data 不下载缓存）

## 限制

- 翻页上限 50 页 × 100 条/页 = 5000 条
- 不返回正文，只返回标题 + 日期 + URL
- cninfo 偶发 503（接口风控 / 节假日维护）— 报错即可，不要无限重试
