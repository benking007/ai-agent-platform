# 独立文本目录生产链

160读取同花顺官方快讯指定频道的连续6小时窗口，按真实seq向前完整分页，必须跨过窗口下界，不以单页或空页冒充完整；每分钟刷新，180秒缓存，并绑定最新原文发布时间+1小时的最迟期限。低频资讯不能套股票tick窗口；超过实际源发布水位不会刷新成ready。默认起止留空，读取实际已证明的rolling窗口，不默认2020全历史；显式越界503。原始标题/摘要、源ID和真实发布时间保留，不生成新闻全文或情绪。161可在同一真实窗口按治理公司名称或独立证券代码精确提及关联，未知新闻分类拒绝。

162/163依赖 `native-research-metadata` 的完整公开研报分页与源scope最新版本。`research_native.publish` 同一事务同步 `open_text_research_index`，API SQL按日期/机构/股票过滤与分页，机构字典按真实机构代码选择最新已观察原名。机构目录明确为当前平台已观察研报发布者集合，带 `global_publisher_inventory=false`，不是某一股票的机构冒充全市场全集，也不是商业供应商代码等价。元数据TTL7天；最新scope过期或物理计数/返回内容损坏拒绝，不能回旧。既有native快照升级后可离线执行 `python -m open_products.text_catalog_worker index-backfill --after CURSOR --limit 50`，按返回next_cursor续跑至complete；空库新采集自动建索引。显式统一迁移已通过research_native.migrate创建新索引/新闻批次表，API不建表。

168直接验证新公告catalog每日完整代、COUNT/内容哈希及稳定平台记录ID，默认最近实际归档日；显式窗口需每一天都有完整批次。既有 `market-announcement-catalog` 标记生产168，原文本表只作稳定ID索引，不依赖旧爬虫启动。公告全集域为治理A股；SSE官方STOCK_TYPE=2/B_STOCK_CODE明确的41只B股可作为非目标排除证据（含900939.SH），禁止按900前缀猜B股。原始D名单的T前缀不剥除，也不会自动给对应数字代码退市身份。新的未知角色仍要求主档更新；深交所B股官方XLS适配必须实际字段验证且不能连通时保持失败，不能猜分类。

只有对应新权威表完全不存在的存量部署可读旧路径；新权威存在后，缺下级索引、过期、损坏、空代不得回旧。

真实collector→本地SQL→source→API-key gateway证据见 `text-cold-start-real-verification-20261106.json`：52条新闻、茅台628研报、31个已观察机构；昨日1029条原始公告中1条官方证实B股排除，1028条治理公告全局HTTP200。茅台当天合法0不伪造报告。均未写远程生产。
