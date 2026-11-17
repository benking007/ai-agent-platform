---
name: us-mutual-fund-stats
description: 美国共同基金统计。从 ICI 获取全部免费发布：Fact Book、美国共同基金/ETF/货基周月季数据，以及全球受监管开放式基金规模与净销售。触发词：美国共同基金统计、ICI、Fact Book、基金申赎、ETF 规模、货基、全球基金流向、worldwide fund flows。
---

# 美国共同基金统计

只跑 `scripts/ici.py`。年鉴走 `icifactbook.org`。公开统计稿走 `www.ici.org`。没有 REST API。不要并进 global-market-data。

覆盖 ICI **全部免费统计发布**，含美国业内申赎和全球开放式基金规模/净销售。会员 xls、政策评论、ICI Viewpoints 不在本 skill。系列清单见 `references/releases.md`，69 张表见 `references/tables.md`。

看全球基金盘子和净销售用 `release --type worldwide`（季度）。看美国业内周度申赎用 `flows` / `etf_flows` / `combined_flows`。

## 标注数据来源

向用户输出任何数字或结论时，必须写明来源为 **ICI**，并带上表号或稿期（如 Fact Book Table 1、Trends 2026-07、worldwide 2026-Q1）。年鉴写 `icifactbook.org`，公开统计稿写 `www.ici.org`。不要写成别的基金数据商。

## 正则抽不出时读全文

凡是抓 HTML 再用表格解析器抽数的：抽取失败不等于没数。页面格式常变。

1. 命令会把原文写到 `downloads/unparsed/`，JSON 带 `handoff=true`、`file` 和 `text`。
2. **必须** Read `file`（或读 JSON 里的 `text`）通读全文，从正文/表格手工抽取用户要的数字。
3. 标注本次实际打开的源与期。全文里也没有就跳过该项。
4. 禁止用邻近数据顶替。不要因为命令没抽出结构化字段就停。

## 前置

- Python 3.10+，`pip install openpyxl`
- 在本 skill 根目录执行

## 命令

```bash
python scripts/ici.py catalog
python scripts/ici.py catalog --what releases
python scripts/ici.py tables --ids 1,3,17 --year 2026
python scripts/ici.py factbook --year 2026 --what full --out downloads
python scripts/ici.py factbook --year 2026 --what ch3 --out downloads
python scripts/ici.py factbook --year 2026 --what app-a --out downloads
python scripts/ici.py release --type trends --period 2026-07
python scripts/ici.py release --type etf --period 2026-07
python scripts/ici.py release --type combined --period 2026-07
python scripts/ici.py release --type uit --period 2026-07
python scripts/ici.py release --type mmf_holdings --period 2026-07
python scripts/ici.py release --type mmf
python scripts/ici.py release --type flows
python scripts/ici.py release --type etf_flows
python scripts/ici.py release --type combined_flows
python scripts/ici.py release --type cef --period 2026-Q2
python scripts/ici.py release --type retirement --period 2026-Q1
python scripts/ici.py release --type worldwide --period 2026-Q1
python scripts/ici.py release --type plan529 --period 2025
python scripts/ici.py release --type defs
python scripts/ici.py get --url "https://www.ici.org/research/stats/trends_07_26"
```

`tables` 必须带 `--ids` 或 `--section`。`--format json|csv`。`--out` 保存 xlsx/pdf。

## 流程

1. 不知道有哪些免费源 → `catalog`。
2. 共同基金**年度**规模 → `tables --ids 1,3`；申赎解释加 `17`；ETF 年频用 `11`；含 ETF 总盘子用 `66`。
3. 当月公开稿 → `release --type trends|etf --period YYYY-MM`（只能是网站上那一期；旧月份会跳到最新稿并失败）。周度估计申赎 → `flows` / `etf_flows` / `combined_flows`（最新页，不用 --period）。
4. 全球开放式基金规模与净销售 → 季度 `worldwide`，`--period YYYY-Qn`。封闭式/退休同样季度。529 → 年份。分类口径 → `defs`。退休/529 页常无 HTML 表，用返回的 `paragraphs`。
5. URL 已知但不在 `--type` 里 → `get --url`。PDF 必须带 `--out`。
6. 回复用表内数字，按「标注数据来源」写出 ICI 与表号或稿期。不要整表贴进对话。

## 口径

- 共同基金序列（Fact Book 1–8、15–64 与 Trends）**不含 ETF**，也不含 FOF。
- 年鉴年频，2026 版到 **2025 年末**。周度 flows 是估计值，与月度 Trends 会不一致。
- `worldwide` 是 ICI 全球受监管开放式基金，按地区/基金类型，季度。
- `--year` 是 Fact Book 版本年。404 就改 `--year` 上一年，不要自动换源。
- 月度/季度公开 HTML（trends、etf、combined、uit、mmf_holdings、cef、worldwide、retirement）**只留最新一期**。旧 `--period` 的 path 会 200 并跳到最新稿，标题里的月份/季度才是真稿期。脚本会核对标题，对不上就失败，**不要把最新一期写进历史序列**。未发布的未来期是 404。历史月/季要会员。`plan529` 多年年末页仍在。
- `www.ici.org` 可能对脚本 403：用网页读取工具打开 `catalog --what releases` 里的 path。不要改走会员 Excel。

## 不覆盖

- `/statistical-report/*.xls`、Trends/ETF 历史 zip（会员）
- Statistical Report Builder
- 单只基金持仓（用 global-market-data `holdings`）
- 政策评论、ICI Viewpoints、新闻稿
