# 常用别名与编码

代码按这些别名解析。未知别名按原字面传给上游。

## EIA `--product` / `prices --source eia`

| 别名 | 含义 | v2 路由 / 产品码 |
|------|------|------------------|
| crude | 美国商业原油库存（不含 SPR） | `petroleum/stoc/wstk` product=`EPC0` duoarea=`NUS` |
| gasoline | 成品汽油库存 | 同上 product=`EPM0` |
| distillate | 馏分油（柴油/取暖油）库存 | 同上 product=`EPD00` |
| jet | 航煤库存 | 同上 product=`EPJK` |
| propane | 丙烷/丙烯库存 | 同上 product=`EPLLPA` |
| wti | WTI 现货周均价 | `petroleum/pri/spt` product=`EPCWTI` |
| brent | 欧洲 Brent 现货 | `petroleum/pri/spt` product=`EPCBRENT` |
| hh | 亨利港天然气现货 | `natural-gas/pri/fut` 或 STEO 序列，默认走 `natural-gas/pri/sum` |

## EIA `weekly-gas`

路由 `natural-gas/stor/wkly`，facet `duoarea=R48` + `process=SWO`。Lower 48 地下储气**工作库存**，十亿立方英尺（BCF），序列 `NW2_EPG0_SWO_R48_BCF`。该路由没有 `NUS`。分区（East / Midwest / South Central / Mountain / Pacific）用 `eia series --route natural-gas/stor/wkly --facet process=SWO`。

`eia series --route` 可传任意 v2 **可查询路由**（leaf）。需要煤、电、AEO、进口分国等、而专用命令没有的，到 `references/eia_v2_routes.json` 查 route/frequency/facets，现场拼 `--route` / `--frequency` / `--facet`，不必先扩 SKILL 别名。不要把父节点（如 `petroleum`、`coal`）当 `--route`。煤价默认不要用 weekly。

美国国内煤（不是 API2 / 纽卡斯尔日度）：

| 路由 | 频率 | 内容 |
|------|------|------|
| `coal/price-by-rank` | annual | 按煤阶价格 |
| `coal/market-sales-price` | annual | 市场销售价 |
| `coal/aggregate-production` | annual | 产量 |
| `coal/consumption-and-quality` | quarterly, annual | 消费与质量 |
| `coal/exports-imports-quantity-price` | quarterly, annual | 进出口量价 |
| `coal/shipments/receipts` | quarterly, annual | 电厂收货 |

例：`eia series --route coal/price-by-rank --frequency annual --limit 12`

`eia steo` 默认取原油产量/需求/价格相关序列；`--series COPRPUS,PATCPUS` 可指定 STEO 序列 ID。

## EIA `weekly-supply --item`

路由 `petroleum/sum/sndw`，facet `series`。

| 别名 | 序列 ID | 含义 |
|------|---------|------|
| production | WCRFPUS2 | 美国原油产量 |
| runs | WCRRIUS2 | 炼厂原油净投料 |
| imports | WCEIMUS2 | 原油进口 |
| exports | WCREXUS2 | 原油出口 |
| spr | WCSSTUS1 | SPR 库存 |
| utilization | WPULEUS3 | 全美炼厂开工率 |

## EIA `refinery --padd`

路由 `petroleum/pnp/wiup`。`--padd all` 取 1–5；也可传 `1`–`5`。

| PADD | 序列 ID |
|------|---------|
| 1 | W_NA_YUP_R10_PER |
| 2 | W_NA_YUP_R20_PER |
| 3 | W_NA_YUP_R30_PER |
| 4 | W_NA_YUP_R40_PER |
| 5 | W_NA_YUP_R50_PER |

## GIE `--area`

`eu` / `ne` / `ai` 走 `type=`。两位国别码走 `country=`（如 `de` `es` `fr` `it` `nl`）。

- `gie storage`：AGSI 气库存（`gasInStorage` / `full` / `injection` / `withdrawal`）
- `gie lng`：ALSI LNG（`lngInventory` / `sendOut` / `dtmi` / `full`）

## USDA PSD `--commodity`

| 别名 | PSD 商品码 | 说明 |
|------|------------|------|
| wheat | 0410000 | 小麦 |
| corn | 0440000 | 玉米 |
| rice | 0422110 | 大米（碾米） |
| soybean | 2222000 | 大豆 |
| soybeans | 2222000 | 同上 |
| cotton | 2631000 | 棉花 |
| sugar | 0612000 | 糖（离心） |
| coffee | 0711100 | 咖啡 |
| cocoa | 0722000 | 可可 |

读 PSD Online 整库 CSV（无需 Key，约 10MB）。不传 `--year` 取该商品最新市场年度。`--country` 常用：`World`（各国加总）/ `United States` / `Brazil` / `China` / `Argentina` / `India` / `Russia` / `Ukraine`；也可传 ISO2（US/BR/CN）或 CSV 内英文国名、PSD 国别码（FIPS，如澳大利亚为 AS）。

## USDA NASS

`--commodity` 用 NASS 英文大写：`CORN` `SOYBEANS` `WHEAT` `COTTON` `RICE`。
`--stat`：`YIELD` `PRODUCTION` `AREA HARVESTED` `AREA PLANTED` `PROGRESS` `CONDITION` `PRICE RECEIVED`。

## FAOSTAT `--domain`

| 码 | 数据集 |
|----|--------|
| QCL | Crops and livestock products（产量） |
| TCL | Crops and livestock products trade |
| PP | Producer Prices |
| FBS | Food Balances (2010–) |
| RFN | Fertilizers |

## BGS `--commodity`

英文矿产名：`copper` `aluminium`/`aluminum`（映射 `aluminium, primary`，不是矿山）`bauxite` `alumina` `zinc` `lead` `nickel` `tin` `iron ore` `gold` `silver` `coal`。`--country` 用 ISO2 或英文国名。BGS 没有 `aluminium, mine`。

## Baker Hughes `rigs`

官网当期 North America Rig Count Report.xlsx 的 **NAM Weekly** 加总。序列约从 2024 年初到当期周五。

| 参数 | 默认 | 含义 |
|------|------|------|
| `--region` | `na` | `us` / `canada` / `na`（美+加+北美合计） |
| `--fuel` | `total` | `oil` / `gas` / `misc` / `total` |
| `--basin` | 无 | 美国盆地名，如 `Permian` `Eagle Ford` `Haynesville`；`--list basins` |
| `--limit` | 12 | 最近 N 个周五 |

不要写成产量或国际月度钻机。

## Gold

| 命令 | 源 | 口径 |
|------|----|------|
| `gold reserves --country CN` | IMF IL `RGV_REVS` / `FTO` | 官方黄金储备，细盎司 + 吨 |
| `gold purchases --country CN` | 同上序列的月末差额 | 不是成交单；重估也会进差额 |
| `gold production --country CN` | BGS `gold, mine` | 矿山产量，黄金多为 kilograms |

国别：ISO2 / ISO3 / 英文名。常用：`CN` `US` `RU` `IN` `TR` `DE` `IT` `FR` `CH` `JP` `GB` `PL` `KZ` `SA`。1 吨 = 32150.7466 细盎司。

## Pink Sheet / IMF `--commodity`

Pink Sheet 关键词（`--source pinksheet`）：`crude` `brent` `wti` `gas` `coal`/`coal_au` `coal_sa` `copper` `aluminum` `gold` `silver` `wheat` `corn` `soybean` `sugar` `coffee` `rice`。

`coal` 与 `coal_au` → `Coal, Australian`；`coal_sa` → `Coal, South African **`。2026-09 当月 Excel **没有**哥伦比亚煤列。

IMF PCPS 指标（`--source imf`，可直接传官方码）：

| 别名 | PCPS |
|------|------|
| crude / oil | POILAPSP |
| brent | POILBRE |
| wti | POILWTI |
| coal / coal_au | PCOALAU |
| coal_sa | PCOALSA |
| copper | PCOPP |
| aluminum | PALUM |
| nickel | PNICK |
| zinc | PZINC |
| lead | PLEAD |
| tin | PTIN |
| iron / iron_ore | PIORECR |
| gold | PGOLD |
| silver | PSILVER |
| wheat | PWHEAMT |
| corn | PMAIZMT |
| soybean | PSOYB |
| sugar | PSUGAISA |
| coffee | PCOFFOTM |

IMF 无哥伦比亚煤码。`PCOAL` 指数码实测无观测，不要用。

## CFTC `--market` / `--report`

先精确匹配合约全名，无命中再子串。`--report`：不传时，**黄金/白银为 `legacy`（非商业多空）**，其余为 `disagg`。显式传入则按传入族。`--combined` 为期货+期权。`--year` 取历史年份。

不要把 Disagg 的 `m_money_*` 写成 Legacy「非商业净多」。四族口径不同，不可混用。TFF 只覆盖金融期货（汇率/股指/利率），**没有**原油/金属/农产品；对原油用 `disagg` 或 `legacy`。CIT 是农产品指数交易商补充。未知市场可传官网全名。

| 别名 | 精确合约名 |
|------|------------|
| crude / cl | WTI FINANCIAL CRUDE OIL - NEW YORK MERCANTILE EXCHANGE |
| brent | BRENT LAST DAY - NEW YORK MERCANTILE EXCHANGE |
| natgas / ng | NAT GAS NYME - NEW YORK MERCANTILE EXCHANGE |
| gold | GOLD - COMMODITY EXCHANGE INC. |
| silver | SILVER - COMMODITY EXCHANGE INC. |
| copper | COPPER- #1 - COMMODITY EXCHANGE INC. |
| wheat | WHEAT-SRW - CHICAGO BOARD OF TRADE |
| corn | CORN - CHICAGO BOARD OF TRADE |
| soybeans | SOYBEANS - CHICAGO BOARD OF TRADE |
| cotton | COTTON NO. 2 - ICE FUTURES U.S. |
| sugar | SUGAR NO. 11 - ICE FUTURES U.S. |
