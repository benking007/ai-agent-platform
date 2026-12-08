---
name: fin-data-aspd-research-pdf
description: 下载 A 股研报 PDF 全文。先调 `fin-data-aspd-research` 拿研报列表 → 取 `infoCode` → 调本 skill 下载 PDF。fin-data 服务自动缓存到本地（默认 `~/.fin-data/aspd-cache/research/`，LRU 30 天，cap 5 GB），同 infoCode 二次请求秒回。数据源东财 pdf.dfcfw.com 公开 URL，已内置防封节流。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-aspd-research-pdf（A 股研报 PDF 下载）

## 何时使用

- 用户已经看过 `fin-data-aspd-research` 给的研报列表，**指名要某份的全文 PDF**
- 用户想本地保存一批研报做长期跟踪
- **不**要直接基于"用户名字"猜 infoCode——先调 `fin-data-aspd-research` 列出来给用户选

## API

```
GET /api/v1/aspd/research/pdf?info_code=<infoCode>&as=<file|json>
```

### 参数

| 参数 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `info_code` | string | — | 必填。从 `fin-data-aspd-research` 返回的 `records[i].infoCode` 直接传 |
| `as` | enum | `file` | `file` = 返回 PDF 二进制（默认，浏览器/curl 直接下载）；`json` = 返回缓存路径 + 大小 |

### 返回（`as=file`）

`200` + `Content-Type: application/pdf` + `Content-Disposition: attachment; filename="<info_code>.pdf"`

### 返回（`as=json`）

```json
{
  "info_code": "AP202605261822876254",
  "cached": false,
  "path": "/root/.fin-data/aspd-cache/research/AP202605261822876254.pdf",
  "bytes": 551171
}
```

- `cached`: true = 命中本地缓存，没碰东财；false = 这次刚从东财抓回来
- `path`: 本机绝对路径，agent/skill 可以直接读

### 错误

| HTTP | error | 含义 |
|---|---|---|
| 400 | `bad_info_code` | info_code 不是字母数字 |
| 503 | `upstream_unavailable` | 东财 PDF URL 拉失败 / 返回 < 1 KB |

## 步骤

1. 用户指定某份研报（标题 / 机构 / 日期）→ 调 `fin-data-aspd-research` 拿到列表
2. 按用户描述匹配 `records[i]`，取 `infoCode`
3. 默认调 `?as=json` 拿路径，告知用户"已下载，本机路径：X"，**不要**把 PDF 二进制贴进对话
4. 如果用户明确要下载链接，给 `?as=file` 的 URL（agim web/聊天客户端能直接打开）

## 缓存

- 同 `info_code` 第二次请求秒回（cached=true），不重抓东财
- LRU 清扫：缓存总和超 `ASPD_PDF_CACHE_MAX_MB`（默认 5120 = 5 GB）时按 mtime 删旧
- env `ASPD_CACHE_ROOT` 可换缓存根目录

## 限制

- 东财 PDF URL 偶发 reverse-proxy 失效（V3.x 已被换过几次）— 报 503 时给用户看 `detail`
- PDF 体积 0.5-3 MB / 份，缓存中常驻
- agent 不应"批量预下载某只股全部研报"——会触发节流 + 大量缓存
