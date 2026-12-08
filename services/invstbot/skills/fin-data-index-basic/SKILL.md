---
name: fin-data-index-basic
description: >-
  查询指数基础参考数据：指数列表（含代码 / 发布商 / 类别 / 基期）+ 申万行业分类树
  （L1/L2/L3 + SW2014/SW2021 双版本）。当用户问「沪深300 指数代码」「上证综指基期」
  「申万一级行业有哪些」「半导体行业代码」时使用。数据源：Tushare HTTP。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-index-basic（指数·基础信息 / 申万分类）

## 何时使用

- 「沪深300 / 中证500 / 上证50 的代码？」
- 「上证综指什么时候发布的？基期 / 基点？」
- 「中证公司发布了哪些综合指数？」
- 「申万一级行业有哪些？二级 / 三级？」（用 `/classify`）
- 「半导体属于申万哪个二级 / 三级行业？」

**不适用**：
- 指数行情（日 / 周 / 月 / 实时） → `fin-data-index-quote`
- 指数成分股权重 → `fin-data-index-component`
- 各家行业指数行情 → `fin-data-index-sector`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/index_basic/rows` — 指数基本信息（index_basic）
参数（全可选）：`ts_code` / `name` / `market`(SSE/SZSE/CSI/CICC/SW/MSCI/...) / `publisher` / `category` / `fields` / `limit`
返回：`items[{ts_code, name, fullname, market, publisher, index_type, category, base_date, base_point, list_date, weight_rule, desc, exp_date}]`

### `GET /v1/datasets/index_classify/rows` — 申万行业分类（index_classify）
参数（全可选）：`index_code` / `level`(L1/L2/L3) / `parent_code`(一级填 0) / `src`(SW2014/**SW2021** 默认推荐 2021)
返回：`items[{index_code, industry_name, level, parent_code, src, industry_code, is_pub}]`

---

## 步骤

1. 「指数代码 → 名称」 → `/basic?ts_code=000300.SH`。
2. 「按发布商找指数」 → `/basic?publisher=中证公司&category=综合指数`。
3. 「申万行业树」 → `/classify?level=L1&src=SW2021`，再用返回的 index_code 递归 L2/L3。
4. 上游错误（503）按原文反馈，**禁止编造**。

---

## 常用指数代码速查

| 代码 | 名称 | 发布商 | 备注 |
|---|---|---|---|
| `000001.SH` | 上证综指 | 中证 | 基期 1990-12-19 / 100 点 |
| `399001.SZ` | 深证成指 | 中证 | |
| `399006.SZ` | 创业板指 | 中证 | |
| `000300.SH` / `399300.SZ` | 沪深300 | 中证 | 大盘代表 |
| `000905.SH` | 中证500 | 中证 | 中盘 |
| `000852.SH` | 中证1000 | 中证 | 小盘 |
| `000688.SH` | 科创50 | 中证 | |
| `931865.CSI` | 中证白酒 | 中证 | 主题 |
| `801080.SI` | 申万电子（一级） | 申万 | SW |
| `CI005001.WI` | 中信石油石化 | 中信 | CI |

---

## 申万行业 SW2014 vs SW2021

申万 2021 版与 2014 版**有重大调整**（如新增"美容护理""社会服务"等一级行业，电子下细分调整等）。除非做老历史分析，否则用 `src=SW2021`。

---

## 示例

```bash
# 找沪深 300
curl "http://localhost:8000/v1/datasets/index_basic/rows?ts_code=000300.SH"

# 中证公司综合指数列表
curl "http://localhost:8000/v1/datasets/index_basic/rows?publisher=中证公司&category=综合指数&limit=50"

# 申万一级行业（SW2021）
curl "http://localhost:8000/v1/datasets/index_classify/rows?level=L1&src=SW2021"

# 申万电子下的二级
curl "http://localhost:8000/v1/datasets/index_classify/rows?parent_code=801080.SI&level=L2&src=SW2021"
```
