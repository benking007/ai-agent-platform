---
name: overseas-earnings-transcripts
description: 海外财报电话会纪要抓取。输入美股代码（AAPL/NVDA）或港股（0700.HK），列出可用纪要并抓取最新或指定季度全文，输出 Markdown + JSON 元数据。主源 stockanalysis.com；备源 fool.com（必须给文章 URL）。触发词：earnings call、transcript、业绩会、电话会纪要、overseas-earnings-transcripts。
---

# 海外财报电话会纪要抓取（stockanalysis / fool）

输入股票代码，完成「发现 → 抓取 → 落盘」：`{TICKER}_{quarter}.md` + `{TICKER}_{quarter}.meta.json`。

## 标注数据来源

向用户列出纪要、引用原文或给出本地路径时，必须写明实际抓取站点与原文 URL。`--ticker` 默认写 stockanalysis.com；`--url` 指向 fool.com 时写 Motley Fool。看 `*.meta.json` 里的源字段，不要写成公司官网或付费纪要库。

## 数据源

| 源 | 说明 |
|---|---|
| **stockanalysis.com** | 主源。美股 `/stocks/{ticker}/transcripts/`；港股 `/quote/hkg/{code}/transcripts/`。文章页需 Referer。全文来自 SvelteKit `__data.json` |
| **fool.com** | 备源。必须 `--url`。没有按 ticker 的列表页 |

## 环境

Python 3.10+，零第三方依赖。在本 skill 根目录执行。

## 命令

```bash
python scripts/fetch_transcripts.py --ticker AAPL --list
python scripts/fetch_transcripts.py --ticker AAPL
python scripts/fetch_transcripts.py --ticker AAPL --quarter q3-2026
python scripts/fetch_transcripts.py --ticker NVDA --all
python scripts/fetch_transcripts.py --ticker 0700.HK --latest
python scripts/fetch_transcripts.py --url "https://www.fool.com/earnings/call-transcripts/2026/08/07/apple-aapl-q3-2026-earnings-call-transcript/"
```

只给 `--ticker`、不带 `--list/--quarter/--all` 时，默认抓最新一期。港股用 `0700.HK` 或四位数字 `0700`。Fool 从 URL 解析 ticker（需含 `aapl-q3-2026` 这种片段）。

## 输出

默认 `./transcripts/`（`--out` 可改）：

```
transcripts/AAPL/q3-2026/AAPL_q3-2026.md
transcripts/AAPL/q3-2026/AAPL_q3-2026.meta.json
transcripts/0700.HK/q2-2026/0700.HK_q2-2026.md
```

stockanalysis：标题 + 链接 + 摘要 + `**Speaker (Role)**` 全文。
fool：标题 + 日期 + DATE/PARTICIPANTS/TAKEAWAYS 等分节。

## 工作流

1. 用户给 ticker → `--list` 或直接抓最新一期
2. 要 Fool 版（TAKEAWAYS/RISKS）→ WebSearch `site:fool.com {ticker} earnings call transcript` 拿 URL，再 `--url`。不要打 Fool 列表页
3. 批量：循环 `--latest`；失败会重试，仍失败则停下来报告，不要换源凑数

## 限制

- SA 单篇不带 Referer 会 400
- Fool 分节排版可能挤在同一行
- 免费源结构可能改版；列表为空时先检查页面结构
