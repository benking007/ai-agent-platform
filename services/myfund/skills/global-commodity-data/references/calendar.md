# 大宗商品数据发布日历

时间均为美国东部时间（ET），夏令时 EDT = UTC-4，冬令时 EST = UTC-5。

## 周度

| 时间 | 发布 | 本 skill 命令 |
|------|------|----------------|
| 周三 10:30 | EIA Weekly Petroleum Status Report（WPSR） | `eia weekly-petroleum` / `eia weekly-supply` / `eia refinery` |
| 周四 10:30 | EIA Weekly Natural Gas Storage Report | `eia weekly-gas` |
| 日更（欧洲 gas day，通常 D+1） | GIE AGSI 气库存 / ALSI LNG | `gie storage` / `gie lng` |
| 周五 15:30 | CFTC Commitments of Traders（截至周二持仓） | `cot` |
| 周五 13:00 | Baker Hughes 北美钻机 | `rigs` |
| 周一（4–11 月） | USDA Crop Progress / Condition | `usda nass --stat PROGRESS` 或 `CONDITION` |

## 月度

| 时间 | 发布 | 命令 |
|------|------|------|
| 每月约 10–12 日 | EIA Short-Term Energy Outlook（STEO） | `eia steo` |
| 每月约 10–12 日 | USDA WASDE | 读报告用官网 PDF；数字用 `usda psd` |
| 月度稍后 | JODI-Oil 世界库 | `jodi` |
| 月初（约 2 日） | World Bank Pink Sheet | `prices --source pinksheet` |
| 月度 | IMF PCPS | `prices --source imf` |
| 月度（通常滞后约 2 个月） | IMF 官方黄金储备 | `gold reserves` / `gold purchases` |
| 交易日延迟 T+2/T+3 | LME 库存 Excel | `lme stocks --out` |
| 每月约 10–14 日 | OPEC Monthly Oil Market Report 附录 Excel | `opec momr` |

## 年度 / 不定期

| 发布 | 命令 / 去向 |
|------|-------------|
| FAOSTAT 作物产量等年更 | `faostat --domain QCL` |
| BGS 世界矿产统计（目前到 2022） | `bgs` |
