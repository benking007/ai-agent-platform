---
name: fed-text
description: 从美联储与欧央行官网获取、搜索并保存公开政策文本。覆盖 FOMC 声明/纪要/实施说明/SEP/发布会、Beige Book、理事演讲与国会证词，以及 ECB 利率决议、合并声明 PDF、货币政策纪要。触发词：美联储、Fed、FOMC、Beige Book、联储纪要、Powell 演讲、联储声明、欧央行、ECB、ECB 决议、Lagarde、fed-text。
---

# 美联储 / 欧央行文本获取与检索

只跑 `scripts/fed_text.py`。Fed 只访问 `www.federalreserve.gov`。ECB 只访问 `www.ecb.europa.eu`。不要自己写爬虫，不要改用第三方镜像或 Exa 凑数。

## 标注数据来源

向用户列出文档、引用要点或给出本地路径时，必须写明来源机构与官网 URL。`--bank fed` 写美联储 / federalreserve.gov；`--bank ecb` 写欧央行 / ecb.europa.eu。不要写成新闻转载或第三方摘要。

## 前置

- Python 3.10+
- Fed：能访问 `https://www.federalreserve.gov`，无第三方依赖
- ECB：`pip install certifi`（系统 CA 对 `ecb.europa.eu` 会 SSL 失败）

## 命令

在本 skill 根目录执行。默认 `--bank fed`。

### 列表

```bash
python scripts/fed_text.py list --type statement --year 2026
python scripts/fed_text.py list --type speech --year 2026 --speaker powell --limit 10
python scripts/fed_text.py list --type beige_book --from 2026-01-01 --to 2026-09-01
python scripts/fed_text.py list --bank ecb --type decision --year 2026 --limit 5
python scripts/fed_text.py list --bank ecb --type accounts --year 2026
```

### 搜索

```bash
python scripts/fed_text.py search --query "inflation" --type minutes --year 2026
python scripts/fed_text.py search --query "labor market" --type speech --year 2026 --in-body --limit 8
python scripts/fed_text.py search --bank ecb --query "inflation" --type decision --year 2026
```

默认搜标题。`--in-body` 才拉正文。ECB `statement` 只有 PDF，不能 `--in-body`。

### 下载

```bash
python scripts/fed_text.py get --type statement --year 2026 --limit 1 --format both --out downloads
python scripts/fed_text.py get --url "https://www.federalreserve.gov/newsevents/pressreleases/monetary20260729a.htm" --format md --out downloads
python scripts/fed_text.py get --bank ecb --type decision --year 2026 --limit 1 --format md --out downloads
python scripts/fed_text.py get --bank ecb --type statement --year 2026 --limit 1 --format pdf --out downloads
```

`--format`：`md` / `pdf` / `both`（默认 `both`）。有 HTML 才写 Markdown。ECB 合并声明只有 PDF，必须 `--format pdf`。

## 参数

| 参数 | 说明 |
|---|---|
| `--bank` | `fed`（默认）或 `ecb` |
| `--type` | Fed：`statement` `minutes` `implementation` `projections` `press_conference` `beige_book` `speech` `testimony` `all`；ECB：`decision` `statement` `accounts` `all` |
| `--year` | 四位年份。不写则当年 |
| `--from` / `--to` | `YYYY-MM-DD` |
| `--speaker` | 仅 Fed 演讲/证词发言人姓，小写，如 `powell` `waller` |
| `--query` | 标题关键词；`search --in-body` 时也匹配正文 |
| `--limit` | list 默认 20，search 默认 10，get 默认 5 |
| `--url` | 仅 `get`，单篇官网链接 |
| `--out` | 保存目录，默认 `downloads` |

## 流程

1. 用户给央行、类型、年份、关键词或 URL。
2. 先 `list` 或 `search`，把标题、日期、链接给用户。
3. 确认后 `get`；用户直接说下载则一步做完。
4. 回复只列本地路径、字数、来源机构与官网 URL，不要把全文贴进对话。
5. 官网失败就原样报告错误。不要改用别的站点凑数。

## 能拿到什么

### Fed

| 类型 | 来源页 | 常见原文 |
|---|---|---|
| statement | FOMC 日历 | HTML + PDF |
| minutes | FOMC 日历 | HTML + PDF |
| implementation | FOMC 日历 | HTML |
| projections | 带星号的会（SEP） | HTML + PDF |
| press_conference | FOMC 日历 | 页面 + `/mediacenter/files/FOMCpresconfYYYYMMDD.pdf` |
| beige_book | 当年总页 / 历史年页 | **PDF 是全书**；HTML 是 summary 页（`--format md` 得到摘要，不是分区全文） |
| speech / testimony | `/newsevents/YYYY-speeches.htm` 等 | HTML；页内若有 PDF 一并下 |

2021 年起 FOMC 材料来自 `fomccalendars.htm`；更早年来自 `fomchistoricalYYYY.htm`。会议逐字稿有五年滞后，本脚本不收录。

### ECB

列表页是懒加载碎片：`/press/govcdec/mopo/{year}/html/index_include.en.html`。

| 类型 | 原文 |
|---|---|
| decision | 利率决议英文 HTML（`ecb.mpYYMMDD~….en.html`） |
| statement | 决议与声明合并 PDF（`ecb.dsYYMMDD~….en.pdf`），无 HTML |
| accounts | 货币政策纪要英文 HTML（`ecb.mgYYMMDD~….en.html`） |

## 限制

- 公开文本，不是 FRED 数据，也不是未解密的 FOMC transcript。
- 查询用英文。中文主题先译成英文再搜。
- Beige Book 的 Markdown 是官网 summary 页；全书用 `--format pdf`。
- `search --in-body` 会逐篇拉 HTML，必须带 `--type` 和 `--year`，不要用 `--type all`。
- 个人阅读和报告引用须注明官网 URL。
- ECB 理事会演讲、经济公报、非货币政策新闻稿不在本 skill。
