---
name: fin-data-stock-basic
description: >-
  查询 A 股基础参考数据：股票列表、曾用名、ST 名单、交易日历。
  当用户问「A 股一共多少只」「某交易所有哪些股票」「这只股票以前叫什么」
  「20260430 哪些股票被 ST 了」「下周哪几天开市」「上交所 5 月有哪些休市日」时使用。
  数据源：Tushare HTTP（fin-data 转发 + 本地 24h 缓存）。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-stock-basic（A 股·股票实体存在 / 历史曾用名 / ST / 交易日历）

A 股 `stock_basic` 的精确代码和全量游标已改走开放库 `GET /v1/datasets/stock_basic/rows`。查询参数是 `code`，不是 `name` / `list_status` / `exchange`。名称搜索、曾用名、ST 和交易日历仍走 fin-data。

## 何时使用

用户问 **A 股股票实体存在 / 历史曾用名 / 是否 ST / 交易日是否开市**，例如：

- 「A 股一共多少只股票？」「上交所有多少只？北交所呢？」
- 「000001.SZ 以前叫什么？什么时候改的名？」
- 「20260430 当天有多少只 ST 股票？」
- 「20260501–20260507 哪几天交易？」
- 「2026 年 5 月上交所一共有几个交易日？」
- 「沪股通标的有哪些？」（is_hs=H）

**不适用**：
- 公司治理面（董事长、注册资本、主营、公告）→ `fin-data-stock-company`
- 行情（日 / 周 / 月线、复权因子）→ `fin-data-stock-quote`
- 涨跌停 / 集合竞价 / 筹码 / 技术因子 → 待 B1.5 上线

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/stock_basic/rows` — A 股股票列表（stock_basic）
参数：`ts_code` / `name` / `market`(主板/创业板/科创板/CDR/北交所) / `list_status`(L上市/D退市/P暂停，默认 L) / `exchange`(SSE/SZSE/BSE) / `is_hs`(N/H/S) / `fields` / `limit`(≤15000)
返回：`items[{ts_code, symbol, name, area, industry, market, list_status, list_date, ...}]`

### `GET /v1/datasets/namechange/rows` — 股票曾用名（namechange）
参数：`ts_code` / `start_date` / `end_date` / `limit`
返回：`items[{ts_code, name, start_date, end_date, ann_date, change_reason}]`

### `GET /v1/datasets/stock_st/rows` — ST 股票列表（stock_st，20160101 起）
参数（**至少一个**）：`ts_code` / `trade_date` / `start_date` / `end_date` / `limit`
返回：`items[{ts_code, name, trade_date}]`

### `GET /v1/datasets/trade_cal/rows` — 交易日历（trade_cal）
参数：`exchange`(SSE/SZSE/CFFEX/SHFE/CZCE/DCE/INE，缺省 SSE) / `start_date` / `end_date` / `is_open`(0/1) / `limit`
返回：`items[{exchange, cal_date, is_open, pretrade_date}]`

---

## 步骤

1. 解析用户问的是「实体列表」「历史曾用名」「ST 名单」还是「交易日历」→ 选对应端点。
2. **市场归属判断**：上交所 SSE / 深交所 SZSE / 北交所 BSE；问"沪股通"→ is_hs=H、"深股通"→ is_hs=S。
3. 调用 HTTP 端点；股票名 → ts_code 反查走 `/basic?name=...`。
4. 摘要 `items`：列表型给"总数 + 前 N 行"；日历型给"区间内交易日数 + 休市日列表"。
5. 上游错误（503）按原文反馈"Tushare 暂不可用 / 限频 / 积分不足"，**禁止编造数据**。

---

## 示例

```bash
# 主板上市中的沪股通标的，前 10 条
curl "http://localhost:8000/v1/datasets/stock_basic/rows?market=主板&list_status=L&is_hs=H&limit=10"

# 平安银行的曾用名变更
curl "http://localhost:8000/v1/datasets/namechange/rows?ts_code=000001.SZ"

# 20260430 当日 ST 名单
curl "http://localhost:8000/v1/datasets/stock_st/rows?trade_date=20260430"

# 上交所 2026 年 5 月交易日历
curl "http://localhost:8000/v1/datasets/trade_cal/rows?exchange=SSE&start_date=20260501&end_date=20260531"
```

---

## 与其他 skill 的关系

| 维度 | 本 skill | tushare-finance | fin-data-stock-company |
|---|---|---|---|
| 颗粒度 | A 股全市场静态 + 历史 | 综合（含港美股 / 期货 / 宏观） | 公司治理面 |
| 端点 | 4 | 220+ 文档汇总 | 3 |
| 何时优先用 | 只问"有哪些 / 历史 / 日历" | 跨市场综合查询、宏观、未覆盖的接口 | 问董事长 / 公告 / 注册资本时 |

`stock_basic` / `namechange` / `trade_cal` 三个接口结果在 fin-data 缓存 24h（白名单中），适合高频调用。
