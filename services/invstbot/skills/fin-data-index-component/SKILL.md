---
name: fin-data-index-component
description: >-
  查询指数成分股权重 + 申万 / 中信行业成分。当用户问「沪深300 成分股有哪些」
  「中证500 权重前 10」「申万半导体含哪些股票」「中信银行行业成分」「茅台属于哪个
  申万行业」时使用。数据源：Tushare HTTP。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-index-component（指数·成分股 + 行业成分）

## 何时使用

- 「沪深300 / 中证500 当前权重 top 10？」
- 「上证50 历史成分股变更？」
- 「申万半导体（801081.SI）含哪些个股？」
- 「贵州茅台属于申万一级哪个行业？」（用 `/member/sw?ts_code=600519.SH`）
- 「中信石油石化（CI005001.WI）含哪些个股？」

**不适用**：
- 大盘指数行情 → `fin-data-index-quote`
- 行业指数行情 → `fin-data-index-sector`
- 申万分类树（无具体股票） → `fin-data-index-basic` 的 `/classify`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/index_weight/rows` — 指数成分股权重（index_weight）
参数（**至少一个**）：`index_code` / `trade_date` / `start_date` / `end_date`
返回：`items[{index_code, con_code, trade_date, weight}]`
- `con_code`：成分股 ts_code
- `weight`：权重（百分比）
适用：沪深300、中证500、上证50、科创50、中证白酒等中证 / 申万发布的指数。

### `GET /v1/datasets/index_member_all/rows` — 申万行业成分（index_member_all）
参数（全可选）：`l1_code` / `l2_code` / `l3_code` / `ts_code` / `is_new`(Y 是 / N 否，默认 Y)
返回：`items[{l1_code, l1_name, l2_code, l2_name, l3_code, l3_name, ts_code, name, in_date, out_date, is_new}]`

### `GET /v1/datasets/ci_index_member/rows` — 中信行业成分（ci_index_member）
参数同申万。返回结构类似。
注：申万与中信是 **两套独立的行业分类体系**，代码不通用。

---

## 步骤

1. 「沪深300 权重 top10」 → `/weight?index_code=000300.SH&trade_date=YYYYMMDD`，按 weight 排序取前 10。
2. 「半导体所有 A 股」 → `/member/sw?l2_code=801081.SI&is_new=Y`。
3. 「按股票反查行业」 → `/member/sw?ts_code=600519.SH&is_new=Y`，查到 l1/l2/l3 三级。
4. 「中信对应」 → `/member/ci?ts_code=...`。
5. 上游错误（503）按原文反馈，**禁止编造**。

---

## 申万 vs 中信行业（关键差异）

| 维度 | 申万 SW | 中信 CICC |
|---|---|---|
| 代码格式 | `801xxx.SI` | `CIxxxxxx.WI` |
| 一级行业数 | 31（SW2021） | 30 左右 |
| 用途 | 中证 / Wind 默认采用 | 中金研究报告默认采用 |
| 更新频率 | 季度 | 半年 |

同一只股票在两套体系下可能归不同行业（如汽车零部件可能 SW 在"汽车"、CI 在"机械"）。

---

## 示例

```bash
# 沪深300 当日权重
curl "http://localhost:8000/v1/datasets/index_weight/rows?index_code=000300.SH&trade_date=20260430&limit=300"

# 申万半导体二级行业成分
curl "http://localhost:8000/v1/datasets/index_member_all/rows?l2_code=801081.SI&is_new=Y"

# 茅台属于申万哪个行业（反查）
curl "http://localhost:8000/v1/datasets/index_member_all/rows?ts_code=600519.SH&is_new=Y"

# 中信银行行业成分
curl "http://localhost:8000/v1/datasets/ci_index_member/rows?l1_code=CI005021.WI&is_new=Y"
```
