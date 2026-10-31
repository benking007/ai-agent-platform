---
name: sec-edgar
description: SEC EDGAR（美国证监会官方文件库）免费接口。覆盖：(1) ticker/公司名→CIK；(2) 美股公司申报文件清单（10-K/10-Q/8-K/13F-HR/Form 4/DEF 14A）；(3) 抓取指定表单最新或区间内全文；(4) 全市场申报正文关键词检索；(5) 当日全市场申报流（daily-index）；(6) 全市场 XBRL 横截面（frames）。无需 API Key。触发词：SEC、EDGAR、10-K、10-Q、8-K、13F、Form 4、内部人交易、当日申报、XBRL 筛选、sec-edgar。
---

# SEC EDGAR 免费接口

美国证监会官方数据。遵守 10 req/s 公平访问（脚本间隔 0.4s）。纯 Python 标准库，零第三方依赖。

## 标注数据来源

向用户输出清单、检索命中、摘要、横截面或本地路径时，必须写明来源为 **SEC EDGAR**，并给出表单类型与原始 URL（文件头部、daily-index 或 frames 接口地址）。不要写成 Yahoo、FMP 或付费申报库。

## 数据源

| 接口 | 用途 |
|---|---|
| `sec.gov/files/company_tickers.json` | ticker/公司名 → CIK |
| `data.sec.gov/submissions/CIK*.json` | 申报清单（`filings.recent`，约最近 1000 条） |
| `efts.sec.gov/LATEST/search-index` | 全文本检索 |
| `sec.gov/Archives/edgar/data/*` | 文件 HTML，脚本转纯文本 |
| `sec.gov/Archives/edgar/daily-index` | 当日全市场申报流（Form 4 / 8-K / 13F 等） |
| `data.sec.gov/api/xbrl/frames` | 全市场某一 XBRL 标签横截面 |

## 环境

Python 3.10+，无第三方依赖。在本 skill 根目录执行。

## 命令

```bash
python scripts/edgar_cli.py --lookup NVDA
python scripts/edgar_cli.py --ticker NVDA --list --limit 10
python scripts/edgar_cli.py --ticker NVDA --list --form 8-K --since 2026-06-01
python scripts/edgar_cli.py --ticker NVDA --form 10-K --latest --out edgar_out
python scripts/edgar_cli.py --ticker NVDA --form 8-K --all --since 2026-08-01 --out edgar_out
python scripts/edgar_cli.py --search "memory supply" --forms 10-K,10-Q --start 2026-01-01 --end 2026-09-03
python scripts/edgar_cli.py --search "HBM4" --forms 10-K --start 2026-01-01
python scripts/edgar_cli.py --daily --form 8-K --limit 20
python scripts/edgar_cli.py --daily --date 2026-09-08 --form 4 --limit 30
python scripts/edgar_cli.py --frame list
python scripts/edgar_cli.py --frame 净利润 --year 2025 --quarter 1 --limit 20
python scripts/edgar_cli.py --frame ResearchAndDevelopmentExpense --year 2025 --quarter 1
```

`--form` 可用 `13F`（映射为 `13F-HR`）、`DEF14A`（映射为 `DEF 14A`），也匹配 `13F-HR/A`、`4/A` 等更正稿。`--latest` / `--all` 必须带 `--form`。`--all` 取 `filings.recent` 里全部匹配项，不是公司全部历史。

检索：只给 `--start` 时截止日取当天；只给 `--end` 时起始日取 2000-01-01。两边都不给则不按日期过滤。

`--daily` 不传 `--date` 时回退最近有索引的交易日。不带 `--form` 只打印各表单计数；带 `--form` 再列出匹配条目（可逗号分隔，如 `4,8-K`）。

`--frame` 用中文别名或原始 us-gaap 标签。资产负债表类自动用 `CY{year}QnI`；损益/现金流用 `CY{year}Qn`。稀释 EPS 单位为 `USD/shares`。默认按数值降序取 `--limit` 家。

## 输出

- 抓取：`{--out}/{TICKER}_{FORM}_{yyyymmdd}.md`（头部含原始 URL）
- 检索/清单/daily/frames：打印到 stdout
- 回复用户时同步写出 SEC EDGAR、表单与 URL

## 工作流

1. 查最近交了什么 → `--list`；重大事件 → `--list --form 8-K`
2. 要年报/季报原文 → `--form 10-K --latest` 或 `--all --since ...`
3. 全市场主题扫描 → `--search "关键词" --forms 10-K,10-Q --start ...`
4. 13F / Form 4 → `--list --form 13F` / `--form 4`（清单）；全文再用 `--latest`/`--all`
5. 当日全市场内部人/8-K → `--daily --form 4` / `--form 8-K`
6. 全市场按科目排序 → `--frame 净利润 --year 2025 --quarter 1`
7. `--ticker` 已内含 CIK 解析，不必先 `--lookup`，除非要确认公司名

## 限制

- 只覆盖美股（SEC 管辖）
- 清单与 `--all` 只覆盖 `submissions.recent`（约最近 1000 条），更早文件不在本脚本范围
- 检索返回命中清单；拿正文需再 `--latest`/`--all`
- frames 不同公司 XBRL 标签口径不完全一致（营收有 `Revenues` 与合同收入标签两种），横截面对比需自行交叉
- 10-K 纯文本常 500KB+；遇 403 检查 UA 是否含联系方式
