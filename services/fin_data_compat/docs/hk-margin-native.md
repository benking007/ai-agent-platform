# 港股与融资融券原生子集（103 / 104 / 174 / 175 / 185）

五项路径、GET/POST 方法和字段目录保留冻结参考，当前均为 `partial`。不需要新表，使用已有 `open_supplementary_batch/fact` 的不可变计数、全批次内容哈希和最新版本先于 TTL 的读取策略。新增离线入口 `python -m open_products.hk_margin_worker`，加载 `services/fin_data/config/hk-margin-runtime.json` 的五项作业；依赖已核验基础 A 股/HK 主档，不允许自行把代码前缀判作股票。API 请求只读 SQL，不下载网页或建表。

| API | 原生数据来源与事实 | 明确省略或边界 |
|---|---|---|
| 103 | 民生证券官网公告提示目录发现最新「可充抵保证金证券、标的券调整通知」，表中「调整后公司折算率(%)」原值，publisher=民生证券，publishDate=真实公告日。 | 不是表中标准折算率，也不是融资保证金比例。日期筛选按公告日。无明确变更生效日、下次变更日则省略；已撤销且费率为破折号不当零。仅公告实际涉及的治理 A 股，ETF/债券不混为股票。 |
| 104 | SSE 官方当天静态文件 data_961.js 融资买入、data_962.js 融券卖出，分别 targetType=1/2；两份实际 staticDate 必须相同。 | 快照日期不是纳入日，entryDate/exitDate 不造。data_960 担保名单没有自己可验证的业务日期，未借用另一文件日期开放 type3。只确证在所读名单的上交所股票，未知/不在此子集并不等于全市场无资格。 |
| 174 | HKEX 卖空证券目录中明确「Change ... Name」变更标记，读取该生效版本与紧邻上一正式 CSV，比对相同 EQTY/HKD 证券的英文交易简称。真实 effectiveDate 来自 CSV。 | 排除 ETF/TRST 与人民币副柜台，不把改名误成代码转板。只发现中文变化时不猜中文名。目录更新日并非发行人原公告日，因此不填 announceDate。只覆盖明确匹配的官方历史事件子集。 |
| 175 | HKEX 年度 Main Board 新上市 Excel 逐行明确「Transfer of Listing from GEM to Main Board」记录及真实 Date of Listing。 | 不把同一公司的工作表续行算两次。不把 prospectus 日期当公告日，不凭同名推旧 GEM 代码或最后交易日。当前自动作业读取当年受支持 xlsx。 |
| 185 | THS 港股 equity.html「公告日期 / 普通股(百万股) / 变动原因 / 变动日期」原表，commonStockNum 精确做单位转换 ×1,000,000。 | 保留原表有效精度，不能声称精确到单股；只提供普通股数量，不把 H 股/本地上市部分当公司总股本，也不把回购量当股数。不从公告日期猜变动日期。默认所读历史自 2020 起；明确日期窗口超出已验证范围返回 50301。 |

有限实数验收：103 近四天 45 条股票费率事实（森合高科真实公司折算率 50%，标准 65%、融资保证金 130% 均没有错映）；104 3358 条两类股票成员；174 17 条真实英文改名（02490：LC LOGISTICS→LC HOLDING，2026-09-10 生效）；175 2 次转板（03774：2026-06-30，06051：2026-04-17）；185 腾讯 2020 年以来 411 次变动记录。生产 collector→本地不可变 SQL→只读 source→API-key gateway 五项 HTTP 均为 200，证据 `hk-margin-real-verification-20261106.json`。没有连接第三方商业 API 作为生产源，也未写远程数据库。

当前资料不足时会失败保留旧事实，不能将未观察的证券返回空集合当作完整覆盖；最新源过期、被删行或改内容必须 503。新公告目录失败不会退旧固定网址续健康水位。

主要原始入口：

- [民生证券公开公告目录](https://www.mszq.com/service/rzrq/notice) / [实数公告](https://www.mszq.com/service/rzrq/article/15844)。
- [上交所融资融券与担保证券名单](https://www.sse.com.cn/services/tradingservice/margin/info/againstmargin/)。
- [HKEX 卖空证券历史目录](https://www.hkex.com.hk/Services/Trading/Securities/Securities-Lists/Designated-Securities-Eligible-for-Short-Selling?sc_lang=en)。
- [HKEX 新上市报告](https://www2.hkexnews.hk/New-Listings/New-Listing-Information/Main-Board?sc_lang=en)。
- [腾讯普通股变动原表](https://basic.10jqka.com.cn/176/HK0700/equity.html)。

检索过但没有拿来伪造成功的入口：华泰公开担保券查询返回业务码 201（无记录），南京证券公开 JS 引用端点返回拒绝页，华林站点 TLS 域名证书不匹配。实现没有关闭 TLS 校验、绕过拒绝页或把这些响应作为数据。
