# 官方宏观与原文归档：运行和口径

本批新增 19 个原生接口，均为 `partial`，公开方法、路径、字段集合与冻结300项参考保持一致；222 的原文类型错误单独勘误，原参考不修改。实际原始文档→SQLite缓存→内部只读API→真实gateway鉴权/投影的19项验收见 `remaining-real-verification-20261106.json`。这是本地实际样本验收，未执行生产迁移或回填。

| API | 数据源和已验证口径 |
| --- | --- |
|192|国家统计局城乡零售：当月/累计金额亿元、同比%；2026-09真实8项。|
|194|国家统计局投资四项累计同比%；2026-09真实4项。更新文档不披露这些项时保留上个已披露观察期，不改日期。|
|195|国家统计局引用海关的人民币货物进出口：当期/累计金额亿元、同比%；差额由同张表取整金额相减，非美元值。|
|197|财政部全国一般公共预算累计支出亿元与累计同比%，不混政府性基金。最新2026Q3真实210199亿元/同比1%。|
|198|统计局房地产开发投资累计亿元与官方可比同比%，8项。|
|199|人民银行“金融机构人民币”信贷收支表；40项亿元，2026-01至09真实360条；未来空列不生成。非本外币、非仅存款类机构。|
|201|SAFE官方BPM6美元季度表30码；单位亿美元，原符号和修订保留。完整工作簿当前3180条；逐码按官方层级路径，不用损坏的第三方描述猜测。|
|205|人社部/省级政府正式转载16项：2026-06，人数万人、收支亿元、失业率%。NBS单月失业率也可独立采入，不以季度平均替代。|
|209|治理后的ETF/LOF/REIT角色，EM真实日主力净流入元÷10000→万元；核验主力=大单+超大单。`pubDate`独立定义为统计交易日，并非渠道精确发布时间。|
|210|Tushare指数000300.SH `pe_ttm`，真实2026-11-05=13.5949；仅China沪深300代表性子集，不冒充全球全覆盖。|
|211|美国财政部TIC GrandTotal(99996)的外国/国际组织净买入长期国债Notes/Bonds，百万美元，不含Bills。不能用AllCountries(69995)替代。|
|212|BIS广义名义有效汇率CA/SE，月均2020=100。注明来源BIS并适用不额外收取数据费用政策，技术限流不变。许可：https://data.bis.org/help/legal 。|
|213|SIA/WSTS公开全球销售数据是3个月移动平均，code150011009，百万美元；未伪装原始单月或授权地区明细。|
|214|Bundesbank BBSEI/M.ERZ.GVB.DE._Z.R10XX 10年期预期实际利率%，仅150011050；不以现期CPI减名义利率猜测。|
|215|EIA MCRFPUS2 美国原油月度日均产量，千桶/日，不是月总量。|
|216|EIA STEO Fig42 8个美国致密油产区实际月度合计，百万桶/日；仅150011054。去掉发布月份及未来占位/预测，不将OECD供应天数冒充原油库存桶数。|
|169|CNINFO等固定官方PDF正文原文，Unicode字符长度截取；公告ID是本地持久主键。|
|170|真实PDF中文1/2gram+Latin-word TF稀疏向量余弦排名，非外部供应商embedding等价，返回原文块与Unicode位置。|
|222|年报/半年报实际管理层讨论分析章节原文；`operationalReview:string`，`publishDate:string(公告发布日期)`，`reportPeriodEnd:string(报告期末)`。参考把正文/日期写成数值且两个日期描述互换，运行契约明确纠正。实际茅台2026半年报6496字。|

## 部署

内部请求前缀为 `/api/open-data/v1/remaining-macro/{number}` 与 `/remaining-text/{number}`，HTTP只读，绝不在请求中下载文件、访问Tushare或建表。显式执行：

```sh
cd services/fin_data
python -m open_products.remaining_worker migrate
python -m open_products.remaining_worker collect --job-file open_products/jobs/remaining-199.json --begin-date 2026-01-01 --end-date 2026-11-06
```

生产统一控制器读取 `open_products/remaining_runtime_jobs.json`，34个job覆盖本批19项及此前16项。每job有固定argv、间隔、TTL、最长进程期限、产品、依赖、全局或可执行主档universe。设置 `FIN_DATA_TUSHARE_TOKEN_FILE` 为仅采集进程可读的密钥文件路径；密钥从文件到内存，不写argv、日志、缓存。部署另需显式完成现有financial business、cb-cache的迁移/采集；291依赖可转债basic缓存，应由统一manifest接入该实际job依赖。

采集最终stdout是结构化 `quality`：真实行数、观察覆盖起止、源与方法版本。失效/缺范围/字段错位/损坏返回失败，不能用重复刷新采集时间冒充新的观察期。新版本先于TTL判定，不允许最新版本过期后旧版复活。月度/季度缺期拆为独立窗口，不宣称连续覆盖。单源文档的已披露期与尚未披露期明确区分。

NBS、PBOC、SAFE采用固定官方目录/表行/下载链接发现，核对正文期次与类型后才发布。最新发布文档下载/字段核验失败不会退回旧URL并续期；旧事实保留但采集健康失败。各job校验真实观察期最大滞后，避免反复采旧文档误报新鲜。SIA地区明细、其他全球市场PE、OECD特定油种库存不在已开放子集。

PDF离线抽取限20MB/600页/200万字符，乱码、加密和扫描图像无法抽取时失败，不输出假正文。稀疏检索使用SQL倒排posting索引与预存norm排序top20，正文/向量hash核验限候选；全库只读取轻量不可变manifest并在数据库聚合索引数量/质量，不全量重读正文，不设1000文档全库硬关。离线`index-backfill --after VERSION --limit 50`逐页修复现存hash已验证版本，返回next_cursor/complete，操作方落盘checkpoint后继续；新采集单文档与manifest同一事务提交。

源API同步工作由FastAPI线程处理且全文查询最多2并发；重计算都在离线采集进程，统一控制器有超时、租约、失败重试和健康水位。生产表写权限只给采集端，在线源服务使用只读账户。

实际官方目录发现复验见 `remaining-discovery-verification-20261106.json`：NBS主发布稿排除记者问答，中文季度不由发布日期倒推；SIA按官方列表时间顺序，不用英文slug字典序。公告universe只枚举market-announcement-catalog按day最新complete批次，采集前核验该证券该日物理数量/checksum与主键/标题/URL，不用未核验legacy旧列表，也不等全史所有day完成。
