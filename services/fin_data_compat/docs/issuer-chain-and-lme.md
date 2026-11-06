# 发行人原文产业关联与LME库存

278/279/280使用本平台 `invstbot:product:SHA256前20位` 命名空间。节点是发行人原文的产品、材料或销售渠道，不伪装第三方供应链分类，不把申万行业改名成产品产业链，不猜上下游客户。

真实CNINFO茅台2026半年度报告：公司明确主营“茅台酒及系列酒的生产与销售”；明确“茅台酒用高粱采取...”原料采购；明确公司产品通过直销/批发代理渠道销售。规则只据此得到5节点、5直接关系；第二个省略主语的小麦不擅自绑定具体产品。关联材料M为上游-1、渠道D为下游1、主产品P；未知重要性省略，不编造等级。节点扁平层级1，原文未证父节点则不填parentCode/ancestorsCodes/industryCode。productCode明确为本节点，而非错误字段描述中的直属父编码。

每条关系保存原PDF文本hash、公告主键、实际发布日期/报告期末、证据句与“去空白Unicode”坐标。280返回这些事实的公司关联，不以采集日期替代披露日。来源修订按公告+证券选最新版本后查TTL，hash/行数不符失败。读取不下载PDF、不运行模型。

289原生公开源是LME官网公开的月度工作簿，**内部有逐交易日**的daily closing stock；2026-09实取22日×9品种=198条。期末总库存单位公吨，futureCode保留官方列AA/AH/CA/CO/NA/NI/PB/SN/ZS，不推断供应商形态编码。该源是全地点/形态合计，countryRegion/warehouseLocation/进出/有效/注销不存在则省略，不能把合计当仓库明细。

真实样本→本地缓存→源HTTP→gateway认证/公开返回验收记录见 `chain-real-verification-20261106.json`。

## 采集与运行

```sh
cd services/fin_data
python -m open_products.chain_worker migrate
python -m open_products.chain_worker issuer --announcement-id 2225
python -m open_products.chain_worker lme
```

`open_products/chain_runtime_jobs.json` 两个job，覆盖这四项。发行人universe只枚举已归档、已验证、未过期且有明确字面证据的PDF；每scope有统一控制器重试/持久进度，某个其他PDF失败不阻止已就绪主体。LME从官方Stocks Summary目录选择实际最新月份链接，无旧URL回退续期，观察日期滞后>90天失败。

## LME逐仓日流完整字段

完整逐仓/形态开收库存、进出与有效/注销数据存在真实外部许可前提。不是“缺表”：LME官方《Warehouse Stock Movements》明确该报告从Online Licensing Portal取得，并要求商业使用/再分发适当许可；官网Stock movement report指向licensed distributors，而非匿名完整下载端点。

- 官方技术格式与公吨定义：https://www.lme.com/-/media/Files/Data/Accessing-market-data/Historical-data/LME-Warehouse--Stock-Movements.pdf
- 实际分发说明：https://www.lme.com/Market-data/Reports-and-data/Warehouse-and-stocks-reports/Stocks-summary/Stock-movement-report
- 当前公开工作簿目录：https://www.lme.com/Market-data/Reports-and-data/Warehouse-and-stocks-reports/Stocks-summary

已实现固定格式适配 `open_products.lme_licensed`：读取官方原始xlsx中的Report Date、Metal、Metal Name、Shape、Country、City、Opening Stock、Delivered In/Out、Closing Stock、On Warrant、Cancelled Warrant；逐行验证“期初+入−出=期末”“有效+注销=期末”，同官方金属/国家/城市合计形态，明确城市粒度。不会用off-warrant库存替代on-warrant，不跨金属混算。

运营拿到实际授权和原始文件后执行：

```sh
python -m open_products.chain_worker lme-licensed --xlsx-file /restricted/lme-original.xlsx --grant-file /restricted/lme-redistribution-grant.json
```

grant要求licensor=LME、commercial_redistribution=true、license_reference、products包含daily_warehouse_stocks、有效期及source_sha256绑定本次原文件。它是运营许可审计记录，不是代码生成的授权；当前未购买/登录/复制任何生产许可凭证。实际文件日期滞后>10天或许可过期拒绝发布，TTL不越过许可到期。配置过许可仓库源后，公共总量job停止覆盖其权威性，避免无提示降级。未经真实授权的完整字段不作为已验收实数能力，公开总库存子集已真实验证。
