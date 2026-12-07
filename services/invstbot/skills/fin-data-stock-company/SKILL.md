---
name: fin-data-stock-company
description: >-
  查询 A 股公司治理面：上市公司基本信息（注册资本/董事长/办公地）、管理层名单、
  全量公告（含 PDF 下载 URL）。当用户问「茅台董事长是谁」「这家公司在哪个城市」
  「最近三个月有哪些公告」「公告全文 PDF」时使用。数据源：Tushare HTTP（fin-data 转发）。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-stock-company（A 股·公司治理面）

上市公司基本信息的精确代码已改走开放库 `GET /v1/datasets/stock_company/rows`。日期列是 `setup_date`。`reg_capital` 保持小数字符串。

## 何时使用

用户问 **公司层面信息：基本信息 / 高管 / 公告**，例如：

- 「贵州茅台的董事长是谁？」
- 「平安银行的注册资本？办公地点？」
- 「600519.SH 最近的董事变更公告？」
- 「2026 年 4 月有哪些 ST 退市相关公告？」
- 「这份公告的 PDF 在哪能下？」

**不适用**：
- 行情数据 → `fin-data-stock-quote`
- 财务三表 / 业绩快报 → 待 B2 上线（fin-data-fina-*）
- 龙虎榜 / 大宗交易 → 待 B3

**相关 skill（ASPD 补充）**：
- 想**按个股**查最近公告（而不是 anns_d 按日期批量）→ `fin-data-aspd-announcements`（直连巨潮 cninfo，按真实 orgId，覆盖 Tushare 拿不到的 601xxx 段）
- 想要个股研报全文 PDF → `fin-data-aspd-research` + `fin-data-aspd-research-pdf`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/stock_company/rows` — 上市公司基本信息（stock_company）
参数：`ts_code` / `exchange`(SSE/SZSE/BSE) / `fields` / `limit`(≤15000)
返回：`items[{ts_code, exchange, chairman, manager, secretary, reg_capital, setup_date, province, city, introduction, website, employees, main_business, business_scope, ...}]`

### `GET /v1/datasets/stk_managers/rows` — 上市公司管理层（stk_managers）
参数：`ts_code`（多个用逗号）/ `ann_date` / `start_date` / `end_date` / `limit`
返回：`items[{ts_code, ann_date, name, gender, lev, title, edu, national, birthday, begin_date, end_date, resume}]`

### `GET /v1/datasets/anns_d/rows` — 上市公司全量公告（anns_d）
参数（**至少一个**）：`ts_code` / `ann_date` / `start_date` / `end_date` / `limit`(≤2000)
返回：`items[{ts_code, name, ann_date, title, url}]`，`url` 是 PDF 下载链接。
注：单次最大 2000 条，跨日范围请按 `ann_date` 循环获取。

---

## 步骤

1. 用户问"董事长 / 注册资本 / 办公地点 / 主营" → `/company`。
2. 用户问"高管 / 董秘 / 任期" → `/managers`。
3. 用户问"公告 / PDF / 年报 / 重要事项" → `/anns`，必须给出至少一个时间或股票约束（不允许空查询全量）。
4. **公告精确查找**：先用 `start_date/end_date` 限定区间再按 `title` 关键词在 items 中过滤。
5. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 贵州茅台基本信息
curl "http://localhost:8000/v1/datasets/stock_company/rows?ts_code=600519.SH"

# 茅台董事会成员
curl "http://localhost:8000/v1/datasets/stk_managers/rows?ts_code=600519.SH"

# 2026-04-01 至 2026-04-30 茅台的所有公告
curl "http://localhost:8000/v1/datasets/anns_d/rows?ts_code=600519.SH&start_date=20260401&end_date=20260430"

# 某日全市场公告（用 ann_date）
curl "http://localhost:8000/v1/datasets/anns_d/rows?ann_date=20260430&limit=200"
```

---

## 注意

- `anns_d` 是 Tushare 单独权限，token 未授权时会返回 503。
- `stock_company` 和 `stk_managers` 在 fin-data 缓存 24h（公司基本信息变化频率低）。
- `anns_d` 不缓存（公告每日新增）。
