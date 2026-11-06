# 031 实时资金流与 093 华证最新评级

`stock_signals_products.py` 保留冻结参考的方法、路径和完整字段目录，两项均为精确子集 `partial`。由离线 worker 读取直接公开源，API 只读本地不可变事实；没有把商业第三方测试接口接入生产。

031 使用东方财富公开行情 `ulist.np/get` 的 **该接口上下文**：f62=主力、f66=超大单、f72=大单，人民币元；要求主力=超大单+大单，代码/市场与已治理证券一致，真实 f124 时点必须在 120 秒内且不能在未来。`stock/get` 的同名 f62 含义不同，不可复用。行情日期由实际 epoch 转上海日期。已通过非零实数（600519，大单 47,919,417，超大单 -41,298,240，主力 6,621,177 元）以及源过期拒绝验证。源时点到期后 503，不能回到日线或先前长 TTL 快照。

控制器 `stock-signals-runtime.json` 的031为单个global `flow-market` 作业，每60秒读取完整A股clist：固定f12升序、每页100、至多4个HTTP请求并发，校验每页total一致、完整页长、全局代码去重和身份稳定次序。逐50股CLI保留为离线诊断，不再为全市场创建119个子进程。与部分源快照不同，这两项业务都只承诺 latest。每股仅保留最新两个版本，避免分钟采集无限长大后触发 2000 版本查询限额；保留最新过期权威，不因清理旧记录复活被覆盖值。MySQL 写入对治理身份按 symbol 排序加锁，压缩使用当前锁定读；API 仍使用独立只读事务。

093 当前 `dataSource=1` 为[华证官方公开查询页](https://www.chindices.com/esg-data.html) JS 直接调用的 `total_score` 与 `scores_and_industry_rankings`。实际600519 最新总分 95.5、AAA，来源更新日2026-09-24；分项却为2026-07-31，因此没有把旧分项拼到新总分。只有两个直接来源同一期时才允许 E/S/G 分值；没有分项等级就不换算。来源更新日与评级发布日期是两种事实，**publishDate 省略**，历史日期筛选明确不支持。不会把历史曲线观察日期改写成发布日期。

[华证官方FAQ](https://www.chindices.com/esg-faq.html) 指明公开查询入口与评级获取方式。[MSCI官方](https://www.msci.com/data-and-analytics/sustainability-solutions/esg-ratings-climate-search-tool) 现引导客户通过 MSCI ONE 取得数据；`dataSource=2` 保持已知未接入分支 HTTP503 / code50301，不用华证、其他机构或自造分数冒充 MSCI。

这两项复用 supplementary 缓存，源 schema 单独冻结两条 `stock_signals_reference.json`，不依赖 API 请求传 schema，不需要新增表。实际 source expiry 输出到 quality，控制器不得以作业完成时间续期旧行情。真实 collector→SQL→source→本地 API-key gateway 验收见 `stock-signals-real-verification-20261106.json`；031 在 tick TTL 内得到200对象，093得到200数组，MSCI分支50301。未向远程生产数据库写入。

实时批量隔离：先校验整个响应的 rc、total、去重代码和交易所角色，再逐股检验 tick、有限金额及主力加总。停牌/无新 tick/缺金额的单股不写0、不阻断其余有效股票；离线 worker 将原始问题行与 `quote_tick_unavailable` / `quote_amount_invalid` 分类写入平台 `open_tail_source_issue`。有问题的整批 quality 为 `partial, complete=false`，全坏为 `failed`，不会标全批就绪；正常股已验证事实仍可在原tick到期前读取，每60秒继续刷新。源整批身份或数量不符时整批拒绝，不先发布看起来正确的前几行。问题表由统一显式迁移建立，API 路径不建表。

031全市场新代使用 `stock_flow_market.migrate(conn)` 显式建立 `open_stock_flow_generation` 与 `open_stock_flow_snapshot`。治理母体与源全量分别核对，未治理源角色、缺失股票、坏金额/旧tick保留issue并使quality partial；有效证券正常可读。整代写入使用单事务及executemany，不逐股远程提交；新坏代/新代缺失证券不会回到旧supplementary值。读端校验整代COUNT/hash，逐证券绑定原f124+120秒，作业完成不会续期。新代全部无效时零有效行失败代会撤旧。

生产容量验收边界：本机2026-11-06有限实测18股、50股及clist首页均被源关闭连接（RemoteProtocolError），0事实；其0.13–0.28秒失败耗时不能推算成功吞吐，未声称真实全市场达标。已完成受控56页/5600治理证券的完整collector→generation→source HTTP与拒旧值、哈希损坏、partial回归；实际网络恢复后的全页耗时/MySQL事务成本仍须运营观测。具体去敏失败证据见 `stock-flow-capacity-verification-20261106.json`。
