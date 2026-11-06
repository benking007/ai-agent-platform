# 226 深市场内基金实时报价离线生产者

显式迁移 `open_products.etf_realtime.migrate(conn)` 建立现有源端使用的 `rt_etf_iopv_snapshot` 和两张批次/内容证明表；已有完整旧表不改角色或覆盖定义。统一 `migrate_open_platform.py` 已接线，API 不执行 DDL。`python -m open_products.etf_realtime_worker` 从 `FIN_DATA_TUSHARE_TOKEN_FILE` 读取授权文件，通过共享限流 transport 对官方 `rt_etf_sz_iopv` **一次无证券筛选请求**读取全批；禁止按数千基金逐个请求。

[官方接口文档](https://tushare.pro/document/2?doc_id=454) 明确仅深市、一次最多5000条可覆盖总量，并区分 price 最新成交价、IOPV参考净值和成交量份/金额元。适配器拒绝空/达到5000上限/重复代码/非深市身份的整批。真实基金身份来自治理主档 `asset_type ETF/LOF/REIT`，不以代码前缀判断；上海没有此数据源，实时分支503。未授权本接口时记录采集失败，不能用日收盘或 IOPV 伪造实时价。

批次中每股严格要求真实 `trade_time` 不早于90秒、不得未来超过5秒、正且有限的 price。其他源字段不缺省为0；IOPV为0或未知不影响一个真实成交价，也不把 IOPV 当 price。坏报价、过期报价、未治理的源证券及完整源缺失治理基金写平台 source issue；有效股票仍可独立读取，quality如实 `partial/complete=false`。所有无效时发布零有效行的失败批次以撤掉旧权威，不能复活上次行情。

全批 SQL 更新是同一事务：替换整表与内容证明、批次数量/哈希，同时保留真实源时点。源读按 batch COUNT/hash 和逐股 proof 验证，篡改价格、丢证明或过期都503。旧只建过实时表的部署保留原严格30秒采集/90秒报价读，首次新采集后启用新批次证明。

`config/etf-realtime-runtime.json` 为20秒全局作业，依赖基金主档，无逐股 universe。每股有效截止为 `min(实际采集时点+30s, 实际tick+90s)`；quality带真实采集时点和源tick范围，控制器不能凭作业完成时间续期。非交易时段不声称旧报价为当前实时。

本地真实采集1088条源记录，其中772条通过治理/价格/鲜度验证，320条问题（含源中未治理基金、过期值或治理主档中此次源缺失的项目）留平台处理。真实159220.SZ price0.593、IOPV0.594，源HTTP及公开 API-key gateway均200，上海503；证明见 `etf-realtime-producer-verification-20261106.json`。采集和迁移只在本地隔离库完成，远程生产库未写入。不能据772有效行宣称1088全量都有效。
