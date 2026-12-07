---
name: fin-data-fund-sales
description: >-
  查询公募基金销售保有规模：渠道占比（年度，2015 年起）+ 销售机构榜单（季度，2021 Q1 起）。
  当用户问「基金销售渠道分布」「银行/券商/独立销售占比」「基金销售机构排名」
  「蚂蚁/天天基金保有规模」时使用。数据源：Tushare。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-fund-sales（基金销售保有规模）

## 何时使用

用户提到 **基金销售 / 保有规模 / 销售渠道 / 蚂蚁基金 / 天天基金 / 银行代销 / 销售机构排名**，例如：
- 「2024 年公募基金销售渠道占比是怎样的？银行还有多少份额？」
- 「2025 Q1 销售机构保有规模 Top 20」
- 「蚂蚁基金近几个季度的非货保有规模变化」

**不适用**：基金净值（用 `fin-data-fund-nav`）；基金持仓（用 `fin-data-fund-portfolio`）。

---

## API（Base 默认 http://localhost:8000）

### `GET /api/v1/findata/fund/sales-ratio` — 渠道销售保有规模占比（fund_sales_ratio，年度）
参数：`year` / `limit`(≤100)
返回：`items[{year, bank(%), sec_comp(%), fund_comp(%), indep_comp(%), rests(%)}]`
口径：商业银行 / 证券公司 / 基金公司直销 / 独立基金销售机构 / 其他。从 2015 年公布。

### `GET /api/v1/findata/fund/sales-vol` — 销售机构保有规模（fund_sales_vol，季度）
参数：`year` / `quarter`(1/2/3/4) / `name`(机构名) / `limit`(≤500)
返回：`items[{year, quarter, inst_name, fund_scale(亿元，股票+混合), scale(亿元，非货), rank}]`
说明：从 2021 Q1 公布；当前总数据约 100~500 行。

---

## 步骤

1. 渠道占比看趋势：传 `year`（或不传看全部年份）。
2. 销售机构排名：传 `year` + `quarter` 看某季度榜；传 `name` 看某机构纵向。
3. 单位注意：`fund_sales_ratio` 字段是百分比；`fund_sales_vol` 字段是亿元。
4. 上游 503 直说"上游不可用"，**禁止编造数据**。
