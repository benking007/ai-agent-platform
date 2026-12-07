---
name: fin-data-hk-basic
description: >-
  查询港股基础信息（股票列表 / 上市状态 / 货币 / 交易单位）+ 港交所交易日历。
  当用户问「腾讯港股代码」「港交所有多少只港股」「香港某天是否开市」时使用。
  数据源：Tushare HTTP。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-hk-basic（港股·基础信息 / 交易日历）

## 何时使用

- 「腾讯港股代码？」「00700.HK 全名？」
- 「港股一共多少只主板？」
- 「20260501 港交所是否开市？」（注意：港股有自己的圣诞节、新年、复活节等）
- 「2026 年 5 月港交所有几个交易日？」

**不适用**：
- 港股行情（日线 / 复权 / 分钟） → `fin-data-hk-quote`
- 港股财务（指标 / 三表） → `fin-data-hk-fina`
- 港股通通道 / 南向资金 → `fin-data-hk-ggt`
- 沪深股通持股（北向） → `fin-data-flow-hsgt`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/hk_basic/rows` — 港股基础信息（hk_basic）
参数（全可选）：`ts_code` / `list_status`(L/D/P) / `fields` / `limit`

**上市状态默认只有 L。** 不传 `list_status`，或传空字符串 / 空白时，与 Tushare 省略该参数一致，只返回上市（L）。退市、暂停必须显式传 `D` 或 `P`；显式 `L` 也按上市过滤。本地镜像 `hk_basic` 用同一条规则。镜像里有表、但按该状态过滤后没有行（例如只有 D/P、没有 L）**不算命中**，会回退 Tushare，空本地不会挡住在线列表。命中本地时响应带 `source=local`。

**本地白名单**（不传 `fields` 且 `source=local` 时就返回这些列）：
`ts_code`, `name`, `enname`, `list_date`, `delist_date`, `list_status`, `list_board`, `market`。
`list_board` 是板块（如主板），本地镜像有这一列。

**和在线字段的差异：**
- 本地表没有 `fullname`、`curr_type`，也没有 `cn_spell`、`trade_unit`、`isin`。
- 不传 `fields` 且本地命中时，**没有** `fullname` / `curr_type`。要公司全称或货币，必须在 `fields` 里点名（例如 `fields=ts_code,name,fullname,curr_type`）。只要请求了白名单以外的列，本地不服务，整请求走 Tushare，这时才有这些在线字段。
- 在线（无 `source=local`）常见字段：`items[{ts_code, name, fullname, enname, cn_spell, list_date, list_status, trade_unit(交易单位股数), isin, curr_type(货币 HKD)}]`。在线默认响应不一定带 `list_board`。

### `GET /v1/datasets/hk_tradecal/rows` — 港股交易日历（hk_tradecal）
参数（全可选）：`start_date` / `end_date` / `is_open`("0" 休 / "1" 交易)
返回：`items[{cal_date, is_open, pretrade_date}]`

---

## 步骤

1. 「找代码」 → `/basic?ts_code=...` 反向取名；或 `/basic` 后筛 `name`。不传 `list_status` 只有上市（L）。问全名或货币时带 `fields=ts_code,name,fullname,enname,curr_type`，否则本地命中没有 `fullname` / `curr_type`。板块看 `list_board`。
2. 「日历」 → `/trade-cal`，按 `start_date/end_date` 限定。
3. 上游错误（503）按原文反馈，**禁止编造**。

---

## 港股代码格式

- 5 位数字 + `.HK`，前导补 0：`00700.HK`（腾讯）/ `00001.HK`（长和）/ `09988.HK`（阿里）
- 与 A 股 `600519.SH` / `000001.SZ` 后缀不同；与美股 `AAPL` 完全不同。

---

## 示例

```bash
# 找腾讯
curl "http://localhost:8000/v1/datasets/hk_basic/rows?ts_code=00700.HK"

# 全部上市港股（前 100 条）
curl "http://localhost:8000/v1/datasets/hk_basic/rows?limit=100"

# 2026 年 5 月港交所交易日
curl "http://localhost:8000/v1/datasets/hk_tradecal/rows?start_date=20260501&end_date=20260531"
```
