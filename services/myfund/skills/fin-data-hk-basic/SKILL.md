---
name: fin-data-hk-basic
description: >-
  查询港股基础信息（股票列表 / 上市状态 / 货币 / 交易单位）+ 港交所交易日历。
  当用户问「腾讯港股代码」「港交所有多少只港股」「香港某天是否开市」时使用。
  数据源：Tushare HTTP。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---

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

### `GET /api/v1/tushare/hk/basic` — 港股基础信息（hk_basic）
参数（全可选）：`ts_code` / `list_status`(L/D/P，默认 L) / `fields` / `limit`
返回：`items[{ts_code, name, fullname, enname, cn_spell, list_date, list_status, trade_unit(交易单位股数), isin, curr_type(货币 HKD)}]`

### `GET /api/v1/tushare/hk/trade-cal` — 港股交易日历（hk_tradecal）
参数（全可选）：`start_date` / `end_date` / `is_open`("0" 休 / "1" 交易)
返回：`items[{cal_date, is_open, pretrade_date}]`

---

## 步骤

1. 「找代码」 → `/basic?ts_code=...` 反向取名；或 `/basic` 全表后筛 `name 含 关键字`。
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
curl "http://localhost:8000/api/v1/tushare/hk/basic?ts_code=00700.HK"

# 全部上市港股（前 100 条）
curl "http://localhost:8000/api/v1/tushare/hk/basic?limit=100"

# 2026 年 5 月港交所交易日
curl "http://localhost:8000/api/v1/tushare/hk/trade-cal?start_date=20260501&end_date=20260531"
```
