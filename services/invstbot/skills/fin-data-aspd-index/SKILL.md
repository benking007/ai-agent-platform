---
name: fin-data-aspd-index
description: ASPD 系列（A 股直连数据源，**非 Tushare**）的导引型 skill。覆盖 fin-data 现有 Tushare/爬虫库**没有**的能力：东财研报 + PDF / 7×24 全球资讯 / **分钟级**主力资金流 / 巨潮公告 / 同花顺一致预期 EPS / 通达信 F10 9 大类 / **五档**实时盘口 / 逐笔成交。当用户问个股研报、机构评级、一致预期、分钟资金流、巨潮公告、F10 文本、五档买卖、替代财联社快讯等时——本 skill 仅做导引，再调下面 1-2 个 fin-data-aspd-* 细分 skill。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-aspd-index（A 股直连数据源 / ASPD 导引）

ASPD = **a-stock-direct**，fin-data 服务下挂载在 `/api/v1/aspd/*` 的子模块。所有端点**免 API key**、独立于 Tushare 通道，专门补 Tushare/本地库**没有**的能力。

> **何时不用本 skill 而走 Tushare 系列？**
> 历史日线 K 线 / 财务三表 / ROE 等结构化指标 / 龙虎榜 / 沪深港通 → 都走 `fin-data-stock-*` `fin-data-fina-*` `fin-data-flow-*`。
> ASPD 只覆盖 Tushare **盖不到**的领域。

---

## 子能力路由表

| 用户意图（关键词） | ASPD skill | 对照的 Tushare skill / 差异 |
|---|---|---|
| 「某股最近研报」「机构评级」「研报里 EPS 预测」 | **fin-data-aspd-research** | Tushare 无个股研报列表接口（仅有 `report_rc` 是宽表，不带 infoCode） |
| 「研报全文 PDF」「下载这份研报」 | **fin-data-aspd-research-pdf** | 需先调 research 拿 `infoCode` → 再下 PDF；本地 LRU 5 GB |
| 「全球财经新闻」「今天大事」「替代财联社快讯」 | **fin-data-aspd-news-global** | Tushare `news` 接口只覆盖 7×24 部分源，本接口走东财 np-weblist；cls.cn 已下线 |
| **「盘中分钟级主力资金流」**「茅台今天主力净买」 | **fin-data-aspd-moneyflow** | Tushare `moneyflow` 只有日级粗粒度；本接口提供分钟级 + 日级 120 日 |
| 「某股最近公告」「业绩说明会」「按标题搜公告」 | **fin-data-aspd-announcements** | Tushare `anns_d` 是按日期批量、本接口按个股；按真实 orgId（覆盖 601xxx 段 Tushare 拿不到的） |
| 「一致预期 EPS」「机构对 X 的盈利预测」「前向 PE」「PE 消化」 | **fin-data-aspd-eps-forecast** | Tushare **没有**同花顺一致预期接口；本接口 1-3 年覆盖 |
| 「公司概况」「股东研究全文」「业内点评」「行业分析」 | **fin-data-aspd-f10** | Tushare 无 F10 文本面接口；本接口 9 大类含 100 KB+ 全文 |
| **「五档买卖」**「买一价」「卖一量」「盘口深度」 | **fin-data-aspd-quote-realtime** | `fin-data-realtime-quotes`（腾讯）只 1 档；本接口通达信 TCP 给 5 档 |
| 「最近几笔成交」「逐笔明细」 | 直接调 fin-data 端点 `GET /api/v1/aspd/transaction/recent`（端点已上线，盘中实测；盘后空数组合法）。独立 skill `fin-data-aspd-transaction` **未上线 / 不可用**，不得假设可加载 | 通达信 transaction()，盘后空数组合法 |

---

## 推荐组合（用户问"对某股全面看一下"的标准三件套）

**估值评估组合**：
1. `fin-data-aspd-research` 拿最近研报 + 机构评级
2. `fin-data-aspd-eps-forecast` 拿未来 1-3 年一致预期 EPS
3. `fin-data-realtime-quotes` 或 `fin-data-aspd-quote-realtime` 拿当前价
4. 算 `forward_pe = price / eps_avg` + `PE 消化时间`

**公告 + 公司面定性**：
1. `fin-data-aspd-f10` 公司概况 / 股东研究 / 行业分析
2. `fin-data-aspd-announcements` 最近公告日期 + 标题
3. （如需正文 PDF）拼 `https://static.cninfo.com.cn/<adjunct_url>` 自取

**盘中资金 + 撮合**：
1. `fin-data-aspd-quote-realtime` 五档盘口
2. `fin-data-aspd-moneyflow` 分钟级主力净流入累计

---

## 通用前置 / 故障

- fin-data 服务必须在 `:8000`（已是默认）
- **`moneyflow` 偶发 503 是上游问题**（push2 / push2his 在大陆住宅 IP 偶发风控），不是 fin-data bug —— 报 503 后告诉用户换网络或稍后重试，**不要重试无限循环**
- 通达信端点（f10 / quote / transaction）走 TCP 7709 进程内串行 + 单 worker；并发请求会排队但不会死
- 所有端点 0 个需要 API key

## 步骤

1. 解析用户意图 → 按上表选 1-2 个 `fin-data-aspd-*` 子 skill
2. **避免一次拉全 9 个** —— 各 ASPD 端点都有自己的节流，无脑全拉浪费 ≥1s/请求 的预算
3. 若意图含**结构化财务指标 / 历史 K 线 / 行业成分**等，**优先走 Tushare 系列**而不是 ASPD（ASPD 不覆盖这些）
4. 上游 503 时如实告知用户「上游接口抽风」，不要捏造数据
