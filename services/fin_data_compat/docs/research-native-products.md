# 研报与实体新闻原生链

本批161、164、165、166、167为真实原生子集，公开路径/方法/字段名对照冻结参考，未更改原始目录。真实公开EM600519报告完整分页54条、原PDF一份及授权只读数据库3条新闻已完成本地源→网关认证→公开响应，见 `research-real-verification-20261106.json`。未向生产写表。

- 161：证券主档准确解析市场角色，原新闻标题/摘要精确命中证券名称或独立六位代码才关联，独立规则相关度5；不猜主题、行业、新闻情绪。实体关联范围为平台已采集的原始新闻，不声称完整覆盖外部全网。
- 164：由原机构评级措辞作显式 `publisher-rating-tone-v1` 语气分类，真实评分/分类，不编全文分析、机会或风险。未知评级不硬分类。来源仅有发布日期，日内截止不支持，明确拒绝；行业概念、供应商相关度量表不猜测。
- 165：独立研报PDF语料；真正的中文1/2gram与Latin-word TF稀疏向量余弦top20。SQL倒排posting+预存norm排名，只有候选原文/hash/向量完整验证，无全库1000文档硬限。页码未可靠定位则省略，不拿分块编号充页码。Unicode位置可还原实际文本。
- 166：原机构 `sRatingName` 优先。例如国信PDF评级为“优于大市”，EM标准化 `emRatingName` 为“增持”，不能混为同一原文。机构代码明确采用EM命名空间，不冒充第三方供应商编码。没有核验数字评级枚举，因此只给原文描述。
- 预测年度：EM返回级别 `currentYear` **不能**锚定逐报告预测年度，年初研报可能仍预测上年。采入PDF后，只有实际预测表的三个 `YYYYE` 列头和EPS数值与元数据均匹配，才给 `T=首预测年-1`、对应EPS（元/股）和PE（倍）。真实2026-11-04茅台报告核定2026E/27E/28E为64.62/70.01/73.98，T=2025；其他未证年度省略。净利润/主营收入/目标价未证不得拿EPS、营业收入或股价冒充。
- 167：同证券、同机构实际前后报告比较原文评级规则，未知或同日顺序不明不判。相同=3、上调=1、下调=2；本地首条不称首次评级，EPS变动不充净利润变动。原文描述含1/2/3/4但schema枚举误只列1，运行模型按描述勘误为1/2/3/4，冻结参考不改。

每证券元数据快照全量分页耗尽并验证hits数量，带窗口/不可变hash/行数/TTL；最新版本过期不退旧版。PDF补全与元数据更新使用按scope锁+版本CAS，避免多个报告并行补全覆盖彼此。元数据再次采集只保留原数据未变且有PDF证据的已核验字段。PDF从固定报告ID生成固定白名单URL，核对证券名称、代码和标题；不接受用户任意URL。

## 运行

```sh
cd services/fin_data
python -m open_products.research_worker migrate
python -m open_products.research_worker collect --stock-code 600519 --begin-date 2020-01-01 --end-date 2026-11-06
python -m open_products.research_worker collect-pdf --stock-code 600519 --guid AP202611041831416424
python -m open_products.research_worker index-backfill --after '' --limit 50
```

调度清单 `open_products/research_runtime_jobs.json` 有元数据与PDF两个job：证券主档universe、报告universe，固定argv、间隔、TTL、最长执行时间和依赖。统一控制器将逐证券/报告的完成状态、失败重试和覆盖水位持久化，按scope恢复，index-backfill另输出next_cursor供迁移续传。在线源路径 `/api/open-data/v1/research-products/{number}` 仅只读本地快照/索引；没有运行时网络代理。

PDF/全文实际再分发权须由运营依来源许可配置；公开可读不自动赋予商业再分发授权。本实现无第三方测试key生产依赖，无付费代理。大PDF/扫描/乱码失败保留错误，不产假正文。
