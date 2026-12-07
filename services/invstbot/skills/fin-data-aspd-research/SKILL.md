---
name: fin-data-aspd-research
description: 查询 A 股个股研报列表（券商研报标题 + 评级 + EPS 预测 + 行业 + infoCode）。数据源东财 reportapi.eastmoney.com 公开接口（免 key），fin-data 服务内置防封节流（≥1s/请求）。当用户问「某股最近有什么研报」「机构对 X 的评级」「卖方一致预期 EPS（仅看研报里写的）」时使用。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-aspd-research（A 股研报列表）

## 何时使用

- 用户问 **某只 A 股最近的研报** / **哪家券商给了什么评级** / **研报里的 EPS 预测**
- 用户想看研报标题、机构、发布日期、行业分类
- **不**用于同花顺机构一致预期 EPS（那是另一个 skill：`fin-data-aspd-eps-forecast`，未来 Week 2 上线）
- **不**用于研报 PDF 全文（PDF 下载用 `fin-data-aspd-research-pdf`，未来 Week 1 后续上线）

## API

### `GET /v1/datasets/research_report/rows`

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `code` | string | ✅ | A 股代码，**必须 6 位数字**（如 `688017`、`600519`）|
| `max_pages` | int | ❌ | 最多拉几页（100 篇/页），默认 5，范围 1-20 |

### 返回

```json
{
  "code": "688017",
  "total": 66,
  "records": [
    {
      "title": "2026年一季度业绩快速增长，人形机器人优势持续巩固",
      "publishDate": "2026-05-26 00:00:00",
      "orgSName": "国信证券",
      "infoCode": "AP202605261676XXXXX",
      "emRatingName": "增持",
      "indvInduName": "半导体",
      "predictThisYearEps": 4.21,
      "predictNextYearEps": 5.83,
      "predictNextTwoYearEps": 7.12
    }
    /* ... */
  ]
}
```

关键字段：

| 字段 | 含义 |
|------|------|
| `title` | 研报标题 |
| `publishDate` | 发布日期（"YYYY-MM-DD HH:MM:SS"） |
| `orgSName` | 机构简称（中信 / 国信 / 招商 …） |
| `infoCode` | 用于拼 PDF URL（PDF 下载走专用接口） |
| `emRatingName` | 东财统一评级（买入 / 增持 / 中性 / 减持 / 卖出） |
| `indvInduName` | 研报标注的行业分类 |
| `predictThisYearEps` | 报告内今年 EPS 预测 |
| `predictNextYearEps` | 明年 EPS 预测 |
| `predictNextTwoYearEps` | 后年 EPS 预测 |

### 错误

| HTTP | error | 含义 |
|---|---|---|
| 400 | `bad_code` | code 不是 6 位数字 |
| 503 | `upstream_unavailable` | 东财接口失败（看 `detail` + `upstream_url`）|

503 是预期发生的事件：东财风控偶发 / 接口字段调整 / 网络抖动。报错就报，不要重试无限循环。

---

## 步骤

1. 解析用户给的股票代码（去掉 .SH / .SZ 后缀，留 6 位数字）
2. 调 `GET /v1/datasets/research_report/rows?code=<code>&max_pages=2`（默认 2-3 页够看，要全量再调 max_pages=20）
3. 按 `publishDate` 倒序展示前 5-10 条：日期 + 机构 + 标题 + 评级
4. 如果用户要 EPS 预测，单独列出 `predictThisYearEps / predictNextYearEps / predictNextTwoYearEps`，加注「预测机构数 < 3 的要谨慎」
5. **不要** dump 全部 records JSON 给用户——挑前 10 条做摘要

## 限制

- 东财 reportapi 是公开 JSON，有 IP 风控（>5 次/秒 或 >200 次/分钟 临封）
- fin-data 服务内 `aspd_em_client.em_get()` 已经做了 ≥1s 间隔节流，单进程并发安全
- 不适合做"拉全市场 5000 只股研报"这种批量查询（会被节流卡住），适合个股粒度

## 与其他 skill 的关系

| 想做的事 | 用哪个 skill |
|---|---|
| 看研报列表 / 标题 / 评级 / EPS 预测 | **本 skill** |
| 看研报 PDF 全文 | `fin-data-aspd-research-pdf`（Week 1 后续） |
| 看同花顺机构一致预期 EPS | `fin-data-aspd-eps-forecast`（Week 2） |
| 用 NL 跨主题搜研报（"AI 算力相关研报"） | `fin-data-aspd-iwencai` **未上线 / 不可用**（原计划 Week 3，需 key）；不得假设可加载。可改用本 skill 按个股拉研报列表后按标题筛选 |
| 看公司财报本身（不是研报） | `fin-data-fina-statement` / `fin-data-fina-indicator`（Tushare） |
