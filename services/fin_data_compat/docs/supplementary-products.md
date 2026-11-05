# 补充数据产品：原生采集、固定读取与实数验收

本轮补充 16 个 **partial** 接口，公开方法、路径、参数名和输出字段名沿用冻结目录。仅提供已核实字段和来源子集；未填字段会省略，不制造供应商私有编码。冻结原文保留，独立口径裁决另外写入运行时字段说明和接口说明。API 请求只读取本平台缓存，不实时代理 Tushare 或第三方测试服务。

| 编号 | 实际来源与支持边界 | 已核实语义 |
|---|---|---|
|190|Tushare `sf_month.stk_endval`|期末社融存量，万亿元×10000→亿元；统计月末，不是公布日。外部190样本误返增量，本平台不复制错误。无官方同比不填。|
|191|Tushare `repo_daily`，仅 `R001.IB`|隔夜全市场质押回购；利率保持百分数；金额万元÷10000→亿元字符串。未知 `rateType` 数字编码不填。|
|193|CFETS 官方中间价 JSON|每1外币兑换人民币；100日元÷100，人民币/外币报价取倒数。来源记录原方向，不声称已验证供应商方向。|
|196|Tushare `sf_month.inc_month`|仅150000075社融增量，亿元，统计月末。|
|200|Tushare `repo_daily`|DR001/007/014/021/1M实际加权利率，百分数，原始观察日期。|
|218|EIA `WPULEUS3`官方历史HTML|炼厂可运行产能利用率，百分数，不除100。|
|219|EIA `WCESTUS1`、`WGTSTUS1`|商业原油不含SPR、总汽油；原始单位**千桶**。|
|220|EIA `RWTC`官方日度历史HTML|库欣WTI现货FOB，美元/桶；不用CL期货代替。|
|221|Tushare `irm_qa_sh`/`irm_qa_sz`|经过主档身份核验的问答原文，问题日和答复日分别保留；未提供的咨询ID等不猜。|
|276|平台 `core_instruments`治理主档|当前CNY A股证券子集，英文名及上市日期仅原表真实值存在才填；不造公司ID、未知上市状态编码。|
|277|Tushare `index_classify`|SW2014真实三级分类及父子关系；不把2014分类重命名为SW2021。|
|281|复用 `financial_products.business` 的 `fina_mainbz type=P`缓存|收入原值元；毛利仅收入减成本与披露主营利润一致时提供。保留 `stockOde` 原文拼写；不虚构产业链编码、占比或披露日期。|
|286|Tushare `ft_mins`+`fut_basic`+期货交易日历|仅验证1分钟；源标记结束时刻减1分钟生成起点。夜盘映射实际交易业务日，不以自然日直接替代。价格单位来自该合约主档，成交额元、手数/持仓手。|
|287|Tushare `fut_wsr`经SHFE品种身份核验|仅已验证金属品种仓单日报汇总；同名INE保税铜即便源误标SHFE也排除；数量保留原单位，不把仓库当地区。|
|291|复用平台真实 `cb_basic`缓存|可转债/可交换债基础子集，非全债券；年限是整数才填整数，不能截断。|
|299|Tushare FXCM `fx_obasic`+`fx_daily`|仅XAUUSD/SILVER，实际现货金银bid/ask中间报价，美元/金衡盎司。不用原油期货冒充现货；铜/Brent尚未支持。|

EIA 的 `endDate` 是每一笔观察日。HTML页的当前发布日不代表各历史行的公布日，故不回填 `publishDate`。静态HTML必须通过系列标题、单位及周/月/工作日表格结构检查后才能入库。

## 部署与离线采集

源代码在 `services/fin_data/open_products/supplementary_{cache,mappings,eia,collectors}.py`；读取路由是 `/api/open-data/v1/supplementary/{number}`，只接受一个有界 `query_json`。已有内部服务鉴权仍适用。生产启动和HTTP读取都不迁移、不采集、不创建worker。

先在 `services/fin_data` 目录使用已配置数据库的独立运维环境执行：

```sh
python -m open_products.supplementary_collectors migrate
python -m open_products.supplementary_collectors collect --number 196 --query-file /secure/jobs/social-flow.json --token-file /secure/tushare-token.txt
python -m open_products.supplementary_collectors collect --number 219 --query-file /secure/jobs/eia-stocks.json
```

`social-flow.json` 示例：`{"indCodes":["150000075"],"beginDate":"2026-09-01","endDate":"2026-09-30"}`。
`eia-stocks.json` 示例：`{"indicatorCodes":["990900001","990900002"],"beginDate":"2026-10-01","endDate":"2026-10-31"}`。

`--token-file` 只在离线采集需要官方权限时读取，不能把token作为命令行值或日志写出。macOS支持RTF密钥文件，Linux运维应使用受限权限纯文本文件。官方业务错误、分页重复/截断、空源、未核实角色和单位均拒绝发布。Tushare权限和频率需要按运行账户授权核实；测试用第三方key不是生产数据依赖。

- 281复用并显式迁移财务业务缓存；291需先按既有CB离线流程建立真实基础缓存。
- 287每次明确一个已核实金属品种；无选择器查询需要所有支持品种scope均存在，不能把只采铜伪装为全市场。
- 286采集前要求真实合约和交易日历匹配；业务日集合缺失则整个批次不发布。
- 299覆盖窗口缩为真实报价日，不能宣称观察不到的末日已有覆盖。
- 缓存默认有效期24小时（发布上限7日），需运维调度刷新。近期行情建议更频繁执行有限窗口作业。没有自动后台采集线程。
- 新表SQL是 `migrations/20261106_supplementary_native.sql`。旧表升级使用显式 `migrate`（检查列后增加hash），或在确认旧表缺列后执行 `20261106_supplementary_fact_integrity_upgrade.sql`。

## 完整性与分页

每个批次记录来源、方法版本、证据SHA256、单位、实际窗口、条数及失效时间。每个事实的独立SHA256绑定批次、自然身份、日期/证券/指标等全部SQL索引及完整payload。

读取前先检查**此次选中的所有scope和所有窗口**的COUNT是否与manifest一致，再校验全部选中事实内容hash，之后才按日期/指标过滤、计数、分页。即使损坏记录在另一页或另一scope，也返回源质量错误50301；不会成功返回空集合或缩小total。旧批次没有hash不能通过，必须重新从真实来源采集，不能用旧字节补hash来假装验证。

版本选择先于TTL：按scope/请求日期确定最新来源与方法，再解析实际覆盖关系，最后检查所选批次是否过期。较新覆盖窗口会使旧版本窗口内记录失效，删除、更正或较短TTL的新版本过期后，均不能复活仍有较长TTL的旧版本。子窗口/跨scope遵循同样规则；只查询未被覆盖的旧窗口仍可用，新旧版本完整覆盖替代后无需旧版本继续有效。分页在SQL中执行，单页计数与全量真实COUNT一致；最大完整性审计窗口50万行/64MB，超出拒绝并拆分日期窗口。并发源读取限4，数据库工作在同步线程及只读事务中，不阻塞async事件循环。

## 验收

`docs/supplementary-real-verification-20261106.json` 保存去密钥实际资料经“离线映射→本地SQLite索引→源HTTP→网关鉴权HTTP→公开响应模型”的16项结果，全为HTTP200。CU2612.SHF有466条真实完整业务日分钟记录，第5页66条，total466；EIA利用率5条、两类库存10条、WTI22条。该证据证明本地实际资料链路，不代表远端生产库已执行迁移或已完成全历史回填。

38项独立回归覆盖原始单位、角色、业务交易日、正式目录字段/最小请求、数据品质、精确分页、其他scope/页面的删行/改内容、拼接窗口损坏、旧schema显式迁移及EIA真实HTML解析。线上发布前需运维迁移、采集需要的产品/窗口，并以生产配置只读验收；本轮未写远端数据库。
