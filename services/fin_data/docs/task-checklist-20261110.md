# fin-data 任务勾选清单

由 `scripts/export_task_checklist.py` 生成，不要手改本文件里的数据列；在「决定」列填写「保留 / 停用 / 启用 / 改造 / 删除 / 迁出」，或直接在同名 CSV 里填写。「建议」按复盘文档 §8 的决策记录预填，仅供参考。

生产启用状态：本版只含代码和配置中的定义，「生产启用」「生产触发」为空，也没有「仅生产库」的行；在生产主机执行 `python3 scripts/export_task_checklist.py --from-db --csv ... --markdown ...` 补齐。

建议汇总：保留 223，停用 94，迁出 14，删除 8，待定 7，启用 7，待确认 2，改造 1

## APScheduler 内置任务（151）

| 编号 | 决定 | 建议 | 建议理由 | 中文名称 | 任务ID | 触发 | 代码默认启用 | 生产启用 | 重复情况 |
|---|---|---|---|---|---|---|---|---|---|
| 1 |  | 保留 |  | 开盘啦全A股采集 | kaipanla_daily | */6 16-23 * * 0-4 | 是 |  |  |
| 2 |  | 保留 |  | 开盘啦七天存储清理 | kaipanla_cleanup | 20 3 * * * | 是 |  |  |
| 3 |  | 保留 |  | 同花快讯 | ths_flash | 3,13,23,33,43,53 * * * * | 是 |  |  |
| 4 |  | 保留 |  | 优品题材 | yp_topic | 20 15,18,21 * * 0-4 | 是 |  |  |
| 5 |  | 保留 |  | 选股通全池 | xuangubao_pool | 6,25,44,59 * * * * | 是 |  |  |
| 6 |  | 保留 |  | 东财机构买卖 | eastmoney_org_trade | 8,33,58 * * * * | 是 |  |  |
| 7 |  | 保留 |  | 情绪异动解读 | emo_mover_interpret | 1,9,17,25,33,41,49,57 * * * * | 是 |  |  |
| 8 |  | 保留 |  | 人气股 | sentiment_popular | 11,41 * * * * | 是 |  |  |
| 9 |  | 保留 |  | 情绪分析 | sentiment_analysis | 2,17,32,47 9-11,13-15 * * 0-4 | 是 |  |  |
| 10 |  | 保留 |  | 健康探针(local-only,5min) | health_probe | 2,7,12,17,22,27,32,37,42,47,52,57 * * * * | 是 |  |  |
| 11 |  | 保留 |  | 健康探针(full+external,每小时) | health_probe_full | 14 * * * * | 是 |  |  |
| 12 |  | 保留 |  | 红K线统计 | kline_stats | 30 15 * * 0-4 | 是 |  |  |
| 13 |  | 保留 |  | 红K线统计-二次校准 | kline_stats_recalibrate | 30 22 * * 0-4 | 是 |  |  |
| 14 |  | 保留 |  | ASPD研报列表入库 | aspd_research_daily | 30 18 * * 0-4 | 是 |  |  |
| 15 |  | 保留 |  | ASPD一致预期入库 | aspd_consensus_daily | 30 19 * * 0-4 | 是 |  |  |
| 16 |  | 保留 |  | ASPD巨潮公告入库 | aspd_announcements_daily | 0 19 * * 0-4 | 是 |  |  |
| 17 |  | 停用 | D5：公告只保留 ASPD（aspd_announcements_daily） | tushare公告离线沉淀 | tushare_announcements_daily | 30 17 * * * | 是 |  |  |
| 18 |  | 保留 |  | ASPD F10公司资料入库 | aspd_f10_daily | 0 20 * * 0-4 | 是 |  |  |
| 19 |  | 保留 |  | 红K短波-周三盘中选股建仓 | redk_weekly_buy | 30 10 * * 2 | 是 |  |  |
| 20 |  | 保留 |  | 红K短波-盘中风控(10:00/11:00) | redk_daily_check | 0 10,11 * * 0-4 | 是 |  |  |
| 21 |  | 保留 |  | 红K短波-盘中风控(13:30/14:30) | redk_daily_check_pm | 30 13,14 * * 0-4 | 是 |  |  |
| 22 |  | 保留 |  | 红K短波-周五14:55强清 | redk_friday_close | 55 14 * * 4 | 是 |  |  |
| 23 |  | 保留 |  | 美股温度日报(周二~六13:30, us_daily入库后) | us_temperature_daily_snapshot | 30 13 * * 1-5 | 是 |  |  |
| 24 |  | 保留 |  | 蛋卷PE估值刷新(NDX+SP500,每月) | danjuan_pe_refresh | 0 4 1 * * | 是 |  |  |
| 25 |  | 保留 |  | 贵金属每日快照采集 | gold_pm_daily | 40 8 * * 0-4 | 是 |  |  |
| 26 |  | 保留 |  | 贵金属快照新鲜度巡检 | gold_pm_freshness | 30 9 * * 0-4 | 是 |  |  |
| 27 |  | 保留 |  | 贵金属每日晨报 | gold_daily_brief | 50 8 * * 0-4 | 是 |  |  |
| 28 |  | 保留 |  | 债券日快照 | bond_daily | 40 8 * * 0-4 | 是 |  |  |
| 29 |  | 停用 | D4：改由同步定义 event_hsgt@1 调度，先停本任务再启用定义 | 南向资金增量入库 | hsgt_daily | 20 8 * * 0-4 | 是 |  | 版本化同步定义:event_hsgt@1 |
| 30 |  | 停用 | D4：改由同步定义 event_block_trade@1 调度，先停本任务再启用定义 | 大宗交易增量入库 | block_trade_daily | 40 17 * * 0-4 | 是 |  | 版本化同步定义:event_block_trade@1 |
| 31 |  | 停用 | D4：改由同步定义 event_rate@1 调度，先停本任务再启用定义 | Shibor/LPR/国债曲线增量入库 | rate_daily | 45 17 * * 0-4 | 是 |  | 版本化同步定义:event_rate@1 |
| 32 |  | 停用 | D4：改由同步定义 event_fina@1 调度，先停本任务再启用定义 | 财务事件增量 | fina_event_daily | 25 17 * * 0-4 | 是 |  | 版本化同步定义:event_fina@1 |
| 33 |  | 保留 |  | 财务三大表增量 | financial_statement_daily | 10 18 * * 0-4 | 是 |  |  |
| 34 |  | 保留 |  | 本地财务数据新鲜度巡检 | local_freshness | 5 9 * * * | 是 |  |  |
| 35 |  | 保留 |  | fund_market_snapshot | fund_market_snapshot | 42 8 * * 0-4 | 是 |  |  |
| 36 |  | 保留 |  | A股智能日报-盘初预览 | a_share_market_preview | 5 9 * * 0-4 | 是 |  |  |
| 37 |  | 保留 |  | A股市场快照-收盘版 | a_share_market_snapshot | 30 16 * * 0-4 | 是 |  |  |
| 38 |  | 停用 | D4：改由同步定义 event_hk_basic@1 调度，先停本任务再启用定义 | 港股基础信息增量 | hk_basic | 20 16 * * * | 是 |  | 版本化同步定义:event_hk_basic@1 |
| 39 |  | 保留 |  | 港股ETF日线 | hk_etf_daily | 20 21 * * 0-4 | 是 |  |  |
| 40 |  | 保留 |  | 港股红K线统计 | hk_kline_stats | 40 22 * * 0-4 | 是 |  |  |
| 41 |  | 停用 | D4：改由同步定义 event_a_stock_basic@1 调度，先停本任务再启用定义 | A股股票状态刷新 | a_stock_basic | 10 16 * * 0-4 | 是 |  | 版本化同步定义:event_a_stock_basic@1 |
| 42 |  | 停用 | D4：改由同步定义 event_etf@1 调度，先停本任务再启用定义 | ETF基础与日线增量 | etf_daily | 35 16 * * 0-4 | 是 |  | 版本化同步定义:event_etf@1 |
| 43 |  | 保留 |  | 东财机构买卖-盘后T日刷新 | eastmoney_org_trade_eod | 0 17 * * 0-4 | 是 |  |  |
| 44 |  | 保留 |  | A股智能日报-盘后定稿 | a_share_market_evening | 35 20 * * 0-4 | 是 |  |  |
| 45 |  | 保留 |  | 债券快照新鲜度巡检 | bond_freshness | 30 9 * * 0-4 | 是 |  |  |
| 46 |  | 保留 |  | 债券晨报 | bond_daily_brief | 55 8 * * 0-4 | 是 |  |  |
| 47 |  | 保留 |  | 宏观看板采集 | fred_macro_daily | 45 8 * * * | 是 |  |  |
| 48 |  | 保留 |  | 宏观每日简报 | macro_daily_brief | 55 8 * * * | 是 |  |  |
| 49 |  | 删除 | XTick 已停更，代码默认停用 | [已退役] XTick 多源新闻 | xtick_news | 8,18,28,38,48,58 9-15 * * 0-4 | 否 |  |  |
| 50 |  | 删除 | XTick 已停更，代码默认停用 | [已退役] XTick 涨跌停/炸板 | xtick_limitboard | 1,6,11,16,21,26,31,36,41,46,51,56 9-11,13-14 * * 0-4 | 否 |  |  |
| 51 |  | 删除 | XTick 已停更，代码默认停用 | [已退役] XTick 打板情绪 | xtick_emotion | 4,9,14,19,24,29,34,39,44,49,54,59 9-11,13-14 * * 0-4 | 否 |  |  |
| 52 |  | 删除 | XTick 已停更，代码默认停用 | [已退役] XTick 集合竞价详情 | xtick_auction | 26 9 * * 0-4 | 否 |  |  |
| 53 |  | 删除 | XTick 已停更，代码默认停用 | [已退役] XTick 1 分钟 K 线 | xtick_minute1m | 40 15 * * 0-4 | 否 |  |  |
| 54 |  | 删除 | XTick 已停更，代码默认停用 | [已退役] XTick 个股资金流 | xtick_moneyflow | 40 15 * * 0-4 | 否 |  |  |
| 55 |  | 删除 | XTick 已停更，代码默认停用 | [已退役] XTick 成交统计 | xtick_amount | 40 15 * * 0-4 | 否 |  |  |
| 56 |  | 删除 | XTick 已停更，代码默认停用 | [已退役] XTick 基本面 | xtick_fundamental | 0 9 * * 0 | 否 |  |  |
| 57 |  | 保留 |  | 资金流全景图-年度切片生成 | economy_flow_year_snapshot | 0 9 5 1 * | 是 |  |  |
| 58 |  | 保留 |  | 财政部年度财政收支爬取 | mof_fiscal_yearly | 30 9 1 2 * | 是 |  |  |
| 59 |  | 保留 |  | 险资配置年度数据爬取 | insurance_assets_yearly | 30 10 1 3 * | 是 |  |  |
| 60 |  | 保留 |  | 外储/顺差/保费年度数据爬取 | annual_macro_yearly | 0 10 1 2 * | 是 |  |  |
| 61 |  | 保留 |  | 银行四项日更 | bank_indicator_daily | 40 18 * * 0-4 | 是 |  |  |
| 62 |  | 保留 |  | 联接/FOF持仓日更 | feeder_holdings_daily | 50 18 * * 0-4 | 是 |  |  |
| 63 |  | 保留 |  | 美股稀疏财务预热 | us_sparse_fina_daily | 15 7 * * * | 是 |  |  |
| 64 |  | 停用 | D1：同一采集器已由独立采集服务调度 | 开放平台-A股实时日行情流 | rt_a_stock_feed | */2 9-11,13-15 * * 0-4 | 是 |  | 独立采集服务:market-rt_stock |
| 65 |  | 停用 | D1：同一采集器已由独立采集服务调度 | 开放平台-指数实时日行情流 | rt_index_feed | */2 9-11,13-15 * * 0-4 | 是 |  | 独立采集服务:market-rt_index |
| 66 |  | 停用 | D1：同一采集器已由独立采集服务调度 | 开放平台-申万行业实时日行情流 | rt_industry_feed | */2 9-11,13-15 * * 0-4 | 是 |  | 独立采集服务:market-rt_industry |
| 67 |  | 保留 |  | 开放平台-财联社概念实时日行情流 | rt_cls_concept_feed | */3 9-11,13-15 * * 0-4 | 是 |  |  |
| 68 |  | 停用 | D1：同一采集器已由独立采集服务调度 | 开放平台-全市场个股实时资金流 | rt_stock_moneyflow | */2 9-11,13-15 * * 0-4 | 是 |  | 独立采集服务:native-031-whole-market-flow |
| 69 |  | 停用 | D1：同一采集器已由独立采集服务调度 | 开放平台-深交所ETF实时日行情 | rt_sz_etf_iopv | */1 9-11,13-15 * * 0-4 | 是 |  | 独立采集服务:native-226-sz-fund-realtime |
| 70 |  | 保留 |  | 开放平台-全市场涨跌分布/涨跌停/资金流日终截面 | eod_market_cross_section | 50 16 * * 0-4 | 是 |  |  |
| 71 |  | 停用 | D1：同一采集器已由独立采集服务调度 | 开放平台-趋势/形态/量价每日选股快照 | eod_daily_screens | 10 17 * * 0-4 | 是 |  | 独立采集服务:market-daily-screen |
| 72 |  | 停用 | D1：同一采集器已由独立采集服务调度 | 开放平台-可转债与中债久期估值日更 | eod_cb_and_tail_daily | 15 18 * * 0-4 | 是 |  | 独立采集服务:cfets-public-valuation |
| 73 |  | 停用 | D1：同一采集器已由独立采集服务调度 | 开放平台-两融标的与ESG评级日更 | gov_margin_targets_esg | 35 19 * * 0-4 | 是 |  | 独立采集服务:native-103-broker-rates |
| 74 |  | 停用 | D1：同一采集器已由独立采集服务调度 | 开放平台-新闻与资讯滚动批次 | text_news_rolling | */5 * * * * | 是 |  | 独立采集服务:native-news-rolling |
| 75 |  | 保留 |  | 开放平台-产业链图谱与可转债预案日更 | text_chain_and_proposals | 40 21 * * 0-4 | 是 |  |  |
| 76 |  | 停用 | D1：同一采集器已由独立采集服务调度 | 开放平台-宏观利率与收益率曲线日更 | macro_economy_curves | 30 7 * * * | 是 |  | 独立采集服务:base-economy-yield-curve |
| 77 |  | 保留 |  | 开放平台-iFund公募基金基础表与水位日更 | ifund_base_sync | 30 20 * * 0-4 | 是 |  |  |
| 78 |  | 保留 |  | 开放平台-iFund公募基金扩展产品批次日更 | ifund_extended_products | 0 21 * * 0-4 | 是 |  |  |
| 79 |  | 保留 |  | 开放平台-过期快照与权威表冗余JSON清理 | open_market_prune_daily | 30 3 * * * | 是 |  |  |
| 80 |  | 保留 |  | 开放平台-网关过期诊断日志清理 | compat_diagnostics_prune | 45 3 * * * | 是 |  |  |
| 81 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-股票ESG评级 | supp_esg_093 | 12 4 * * * | 是 |  | 独立采集服务:native-093-huazheng-latest |
| 82 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-融资融券标的 | supp_margin_targets_104 | 24 4 * * * | 是 |  | 独立采集服务:native-104-sse-targets |
| 83 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-港股简称变更 | supp_hk_names_174 | 36 4 * * * | 是 |  | 独立采集服务:native-174-hk-names |
| 84 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-港股转板 | supp_hk_transfers_175 | 48 4 * * * | 是 |  | 独立采集服务:native-175-hk-transfers |
| 85 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-港股股本变动 | supp_hk_shares_185 | 3 5,17 * * * | 是 |  | 独立采集服务:native-185-hk-shares |
| 86 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-社融存量 | supp_sf_stock_190 | 7 5,17 * * * | 是 |  | 独立采集服务:native-190 |
| 87 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-质押式回购 | supp_repo_191 | 12 5,17 * * * | 是 |  | 独立采集服务:native-191 |
| 88 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-社会消费品零售 | supp_retail_192 | 4 2 * * 0,3 | 是 |  | 独立采集服务:native-192 |
| 89 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-CFETS人民币汇率 | supp_cfets_193 | 16 5,17 * * * | 是 |  | 独立采集服务:native-193 |
| 90 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-固定资产投资 | supp_fai_194 | 8 2 * * 0,3 | 是 |  | 独立采集服务:native-194 |
| 91 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-货物贸易 | supp_goods_trade_195 | 12 2 * * 0,3 | 是 |  | 独立采集服务:native-195 |
| 92 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-社融增量 | supp_sf_flow_196 | 21 5,17 * * * | 是 |  | 独立采集服务:native-196 |
| 93 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-财政支出 | supp_fiscal_197 | 16 2 * * 0,3 | 是 |  | 独立采集服务:native-197 |
| 94 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-房地产投资 | supp_real_estate_198 | 20 2 * * 0,3 | 是 |  | 独立采集服务:native-198 |
| 95 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-人民币信贷收支 | supp_rmb_credit_199 | 24 2 * * 0,3 | 是 |  | 独立采集服务:native-199 |
| 96 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-DR资金利率 | supp_dr_200 | 26 5,17 * * * | 是 |  | 独立采集服务:native-200 |
| 97 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-BPM6国际收支 | supp_bpm6_201 | 28 2 * * 0,3 | 是 |  | 独立采集服务:native-201 |
| 98 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-就业与社保 | supp_employment_205 | 32 2 * * 0,3 | 是 |  | 独立采集服务:native-205 |
| 99 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-场内基金资金流 | supp_etf_flow_209 | 5 18 * * 0-4 | 是 |  | 独立采集服务:native-209 |
| 100 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-沪深300估值 | supp_equity_pe_210 | 22 18 * * 0-4 | 是 |  | 独立采集服务:native-210 |
| 101 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-外资买入美国债券 | supp_tic_211 | 36 2 * * 0,3 | 是 |  | 独立采集服务:native-211 |
| 102 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-BIS有效汇率 | supp_bis_212 | 40 2 * * 0,3 | 是 |  | 独立采集服务:native-212-CA；独立采集服务:native-212-SE |
| 103 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-WSTS半导体销售 | supp_wsts_213 | 44 2 * * 0,3 | 是 |  | 独立采集服务:native-213 |
| 104 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-德国10年实际收益率 | supp_bundesbank_214 | 48 2 * * 0,3 | 是 |  | 独立采集服务:native-214 |
| 105 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-EIA月度原油产量 | supp_eia_crude_215 | 52 2 * * 0,3 | 是 |  | 独立采集服务:native-215 |
| 106 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-EIA月度STEO | supp_eia_steo_216 | 56 2 * * 0,3 | 是 |  | 独立采集服务:native-216 |
| 107 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-EIA周度炼厂开工率 | supp_eia_refinery_218 | 31 5,17 * * * | 是 |  | 独立采集服务:native-218 |
| 108 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-EIA周度库存 | supp_eia_stocks_219 | 36 5,17 * * * | 是 |  | 独立采集服务:native-219 |
| 109 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-WTI原油价格 | supp_wti_220 | 41 5,17 * * * | 是 |  | 独立采集服务:native-220 |
| 110 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-互动问答 | supp_consultations_221 | 46 5,17 * * * | 是 |  | 独立采集服务:native-221 |
| 111 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-证券基础信息 | supp_sec_basic_276 | 48 5,17 * * * | 是 |  | 独立采集服务:native-276 |
| 112 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-申万行业信息 | supp_industry_277 | 51 5,17 * * * | 是 |  | 独立采集服务:native-277 |
| 113 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-主营产品 | supp_main_products_281 | 54 5,17 * * * | 是 |  | 独立采集服务:native-281 |
| 114 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-期货分钟行情 | supp_fut_mins_286 | 56 5,17 * * * | 是 |  | 独立采集服务:native-286 |
| 115 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-上期所金属库存 | supp_shfe_wsr_287 | 57 5,17 * * * | 是 |  | 独立采集服务:native-287 |
| 116 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-LME金属库存 | supp_lme_289 | 40 6 * * * | 是 |  | 独立采集服务:native-lme-closing-stock |
| 117 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-债券基础信息 | supp_cb_basic_291 | 58 5,17 * * * | 是 |  | 独立采集服务:native-291 |
| 118 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-黄金白银现货 | supp_spot_fx_299 | 59 5,17 * * * | 是 |  | 独立采集服务:native-299 |
| 119 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-申万行业树 | mkt_industry_tree | 6 1 * * * | 是 |  | 独立采集服务:market-a_daily；独立采集服务:market-a_daily_basic；独立采集服务:market-a_factor；独立采集服务:market-index_daily；独立采集服务:market-index_weights；独立采集服务:market-industry_daily；独立采集服务:market-industry_members；独立采集服务:market-industry_tree |
| 120 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-全市场融资融券 | mkt_market_margin | 12 1 * * * | 是 |  | 独立采集服务:market-market_margin |
| 121 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-全市场日线 | mkt_market_daily | 18 1 * * * | 是 |  | 独立采集服务:market-industry_daily；独立采集服务:market-industry_members；独立采集服务:market-industry_tree；独立采集服务:market-market_daily；独立采集服务:market-market_limits；独立采集服务:market-market_moneyflow |
| 122 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-全市场涨跌停价 | mkt_market_limits | 24 1 * * * | 是 |  | 独立采集服务:market-industry_daily；独立采集服务:market-industry_members；独立采集服务:market-industry_tree；独立采集服务:market-market_daily；独立采集服务:market-market_limits；独立采集服务:market-market_moneyflow |
| 123 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-全市场资金流 | mkt_market_moneyflow | 30 1 * * * | 是 |  | 独立采集服务:market-market_daily；独立采集服务:market-market_limits；独立采集服务:market-market_moneyflow |
| 124 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-港股现金分红 | mkt_hk_dividends | 36 1 * * * | 是 |  | 独立采集服务:market-hk_dividends |
| 125 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-个股资金流 | mkt_stock_moneyflow | 4 7 * * * | 是 |  | 独立采集服务:market-stock_moneyflow |
| 126 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-A股日线 | mkt_a_daily | 8 7 * * * | 是 |  | 独立采集服务:market-a_daily；独立采集服务:market-a_factor；独立采集服务:market-industry_daily；独立采集服务:market-industry_members；独立采集服务:market-industry_tree |
| 127 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-A股复权因子 | mkt_a_factor | 12 7 * * * | 是 |  | 独立采集服务:market-a_daily；独立采集服务:market-a_factor；独立采集服务:market-industry_daily；独立采集服务:market-industry_members；独立采集服务:market-industry_tree |
| 128 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-A股每日指标 | mkt_a_daily_basic | 16 7 * * * | 是 |  | 独立采集服务:market-a_daily_basic；独立采集服务:market-industry_members；独立采集服务:market-industry_tree |
| 129 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-个股融资融券明细 | mkt_stock_margin | 20 7 * * * | 是 |  | 独立采集服务:market-stock_margin |
| 130 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-龙虎榜明细 | mkt_stock_top | 24 7 * * * | 是 |  | 独立采集服务:market-stock_top |
| 131 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-龙虎榜营业部 | mkt_stock_brokers | 28 7 * * * | 是 |  | 独立采集服务:market-stock_brokers |
| 132 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-业绩披露时间 | mkt_stock_disclosure | 32 7 * * * | 是 |  | 独立采集服务:market-stock_disclosure |
| 133 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-高管持股变动 | mkt_stock_executive_changes | 36 7 * * * | 是 |  | 独立采集服务:market-stock_executive_changes |
| 134 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-公司管理层 | mkt_stock_managers | 40 7 * * * | 是 |  | 独立采集服务:market-stock_managers |
| 135 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-A股分红 | mkt_stock_dividend | 44 7 * * * | 是 |  | 独立采集服务:market-stock_dividend |
| 136 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-股票增发 | mkt_stock_offerings | 48 7 * * * | 是 |  | 独立采集服务:market-stock_offerings |
| 137 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-股权质押 | mkt_stock_pledges | 52 7 * * * | 是 |  | 独立采集服务:market-stock_pledges |
| 138 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-股份回购 | mkt_stock_repurchase | 56 7 * * * | 是 |  | 独立采集服务:market-stock_repurchase |
| 139 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-十大流通股东 | mkt_stock_float_holders | 6 12 * * * | 是 |  | 独立采集服务:market-stock_float_holders；独立采集服务:market-stock_major_holders |
| 140 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-十大股东 | mkt_stock_major_holders | 10 12 * * * | 是 |  | 独立采集服务:market-stock_float_holders；独立采集服务:market-stock_major_holders |
| 141 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-机构调研 | mkt_stock_research | 14 12 * * * | 是 |  | 独立采集服务:market-stock_research |
| 142 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-指数日线 | mkt_index_daily | 18 12 * * * | 是 |  | 独立采集服务:market-index_daily；独立采集服务:market-industry_daily；独立采集服务:market-industry_tree |
| 143 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-指数权重 | mkt_index_weights | 22 12 * * * | 是 |  | 独立采集服务:market-index_weights；独立采集服务:market-industry_members；独立采集服务:market-industry_tree |
| 144 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-申万行业日线 | mkt_industry_daily | 26 12 * * * | 是 |  | 独立采集服务:market-a_daily；独立采集服务:market-a_factor；独立采集服务:market-index_daily；独立采集服务:market-industry_daily；独立采集服务:market-industry_members；独立采集服务:market-industry_tree |
| 145 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-申万行业成分 | mkt_industry_members | 30 12 * * * | 是 |  | 独立采集服务:market-a_daily；独立采集服务:market-a_daily_basic；独立采集服务:market-a_factor；独立采集服务:market-index_weights；独立采集服务:market-industry_daily；独立采集服务:market-industry_members；独立采集服务:market-industry_tree |
| 146 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-港股现金流量表 | mkt_hk_cashflow | 6 22 * * * | 是 |  | 独立采集服务:market-hk_cashflow |
| 147 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-港股资产负债表 | mkt_hk_balance | 10 22 * * * | 是 |  | 独立采集服务:market-hk_balance |
| 148 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-港股利润表 | mkt_hk_income | 14 22 * * * | 是 |  | 独立采集服务:market-hk_income |
| 149 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-港股日线 | mkt_hk_daily | 18 22 * * * | 是 |  | 独立采集服务:market-hk_daily；独立采集服务:market-hk_factor |
| 150 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-港股复权因子 | mkt_hk_factor | 22 22 * * * | 是 |  | 独立采集服务:market-hk_daily；独立采集服务:market-hk_factor |
| 151 |  | 停用 | D1：涉及产品已全部由独立采集服务刷新 | 开放平台-港股估值换手 | mkt_hk_metrics | 26 22 * * * | 是 |  | 独立采集服务:market-hk_metrics |

## 只有命令、无内置行（15）

| 编号 | 决定 | 建议 | 建议理由 | 中文名称 | 任务ID | 触发 | 代码默认启用 | 生产启用 | 重复情况 |
|---|---|---|---|---|---|---|---|---|---|
| 152 |  | 待确认 | 代码里没有调度，只可能存在于生产 cron_tasks | 过期表数据清理 | cleanup_tables | 仅生产库行或同步定义 |  |  |  |
| 153 |  | 保留 | 由版本化同步定义调度（生产已启用） | 港股 ETF / 指数主档（港交所名单） | hk_etf_index | 仅生产库行或同步定义 |  |  | 版本化同步定义:event_hk_etf_index@1 |
| 154 |  | 迁出 | 策略 / Agent 任务，不属于数据采集 | 行业龙头每日导入 | industry_leaders_daily | 仅生产库行或同步定义 |  |  |  |
| 155 |  | 迁出 | 策略 / Agent 任务，不属于数据采集 | 行业龙头每周汇总 | industry_leaders_weekly | 仅生产库行或同步定义 |  |  |  |
| 156 |  | 迁出 | 策略 / Agent 任务，不属于数据采集 | 模拟盘每日卖出 | paper_trade_daily_sell | 仅生产库行或同步定义 |  |  |  |
| 157 |  | 迁出 | 策略 / Agent 任务，不属于数据采集 | 模拟盘每周买入 | paper_trade_weekly_buy | 仅生产库行或同步定义 |  |  |  |
| 158 |  | 迁出 | 策略 / Agent 任务，不属于数据采集 | 模拟盘每周快照 | paper_trade_weekly_snapshot | 仅生产库行或同步定义 |  |  |  |
| 159 |  | 迁出 | 策略 / Agent 任务，不属于数据采集 | 红K选股 | red_k_pick | 仅生产库行或同步定义 |  |  |  |
| 160 |  | 迁出 | 策略 / Agent 任务，不属于数据采集 | 反转选股 v2（stock-tracker Agent） | reversal_pick_v2 | 仅生产库行或同步定义 |  |  |  |
| 161 |  | 迁出 | 策略 / Agent 任务，不属于数据采集 | 龙头模拟交易（stock-tracker Agent） | stock_tracker_leader_pick | 仅生产库行或同步定义 |  |  |  |
| 162 |  | 迁出 | 策略 / Agent 任务，不属于数据采集 | 盘前简报（stock-tracker Agent） | stock_tracker_morning_brief | 仅生产库行或同步定义 |  |  |  |
| 163 |  | 迁出 | 策略 / Agent 任务，不属于数据采集 | 组合视图（stock-tracker Agent） | stock_tracker_portfolio_view | 仅生产库行或同步定义 |  |  |  |
| 164 |  | 保留 | 由版本化同步定义调度（生产已启用） | 美股主档 | us_basic | 仅生产库行或同步定义 |  |  | 版本化同步定义:event_us_basic@1 |
| 165 |  | 保留 | 由版本化同步定义调度（生产已启用） | 美股 ETF 主档 | us_etf | 仅生产库行或同步定义 |  |  | 版本化同步定义:event_us_etf@1 |
| 166 |  | 待确认 | 代码里没有调度，只可能存在于生产 cron_tasks | Yahoo 行情缓存预热 | yahoo_cache_preheat | 仅生产库行或同步定义 |  |  |  |

## 进程内硬编码（5）

| 编号 | 决定 | 建议 | 建议理由 | 中文名称 | 任务ID | 触发 | 代码默认启用 | 生产启用 | 重复情况 |
|---|---|---|---|---|---|---|---|---|---|
| 167 |  | 保留 | D5：A 股日线唯一写入者 | A 股日线盘后增量（15:10） | ops_incremental_daily_1510 | 10 15 * * 0-5 | 是 |  |  |
| 168 |  | 保留 | D5：A 股日线唯一写入者 | A 股日线盘后增量（16:40） | ops_incremental_daily_1640 | 40 16 * * 0-5 | 是 |  |  |
| 169 |  | 保留 | D5：A 股日线唯一写入者 | A 股日线盘后增量（22:10） | ops_incremental_daily_2210 | 10 22 * * 0-5 | 是 |  |  |
| 170 |  | 待定 | 与同步定义 quality_gate 二选一 | 每日数据质量检查 | ops_quality_daily_check | 30 23 * * * | 是 |  |  |
| 171 |  | 改造 | D5：去掉 A 股日线、每日指标、复权部分，保留港股和申万行业 | Tushare 镜像日终刷新（A 股/港股日线、指标、复权、申万行业） | data_mirror_daily_refresh | 0 21 * * mon-fri | 是 |  |  |

## 版本化同步定义（21）

| 编号 | 决定 | 建议 | 建议理由 | 中文名称 | 任务ID | 触发 | 代码默认启用 | 生产启用 | 重复情况 |
|---|---|---|---|---|---|---|---|---|---|
| 172 |  | 停用 | D5：A 股日线唯一写入者为盘后增量，本定义保持不启用 | A 股日终三件套（日线、每日指标、复权） | a_eod_bundle@1 | 5 21 * * 0-4 | 否 |  |  |
| 173 |  | 停用 | D5：A 股日线唯一写入者为盘后增量，本定义保持不启用 | A 股日线（三件套子项） | a_daily@1 | 手动 | 否 |  |  |
| 174 |  | 停用 | D5：A 股日线唯一写入者为盘后增量，本定义保持不启用 | A 股每日指标（三件套子项） | a_daily_basic@1 | 手动 | 否 |  |  |
| 175 |  | 停用 | D5：A 股日线唯一写入者为盘后增量，本定义保持不启用 | A 股复权因子（三件套子项） | adj_factor@1 | 手动 | 否 |  |  |
| 176 |  | 待定 | 港股日线写入者另行收敛（mirror_hk_daily 有 3 个写入者） | 港股日线 | hk_daily@1 | 20 20 * * 0-4 | 否 |  |  |
| 177 |  | 待定 | readiness=blocked，尚不能启用 | 基金净值 | fund_nav@1 | 35 21 * * 0-4 | 否 |  |  |
| 178 |  | 待定 | readiness=blocked，尚不能启用 | 申万行业日线 | sw_sector@1 | 45 21 * * 0-4 | 否 |  |  |
| 179 |  | 待定 | 不在 D5 范围内，写入者另行确定 | 美股日线 | us_daily@2 | 0 10 * * 1-5 | 否 |  |  |
| 180 |  | 待定 | readiness=blocked，尚不能启用 | 财务报表与财务指标 | financial@1 | 20 17 * * 0-4 | 否 |  |  |
| 181 |  | 启用 | D4：主数据改由同步定义调度，先停内置任务 a_stock_basic | A 股主档 | event_a_stock_basic@1 | 10 16 * * 0-4 | 否 |  | APScheduler 内置任务:a_stock_basic |
| 182 |  | 启用 | D4：主数据改由同步定义调度，先停内置任务 hk_basic | 港股主档 | event_hk_basic@1 | 20 16 * * * | 否 |  | APScheduler 内置任务:hk_basic |
| 183 |  | 保留 | 生产已启用 | 港股 ETF / 指数主档 | event_hk_etf_index@1 | 45 16 * * 0-4 | 否 |  | 只有命令、无内置行:hk_etf_index |
| 184 |  | 保留 | 生产已启用 | 美股主档 | event_us_basic@1 | 0 6 * * 1-5 | 否 |  | 只有命令、无内置行:us_basic |
| 185 |  | 保留 | 生产已启用 | 美股 ETF 主档 | event_us_etf@1 | 20 6 * * 1-5 | 否 |  | 只有命令、无内置行:us_etf |
| 186 |  | 启用 | D4：主数据改由同步定义调度，先停内置任务 etf_daily | A 股 ETF 主档与日线 | event_etf@1 | 35 16 * * 0-4 | 否 |  | APScheduler 内置任务:etf_daily |
| 187 |  | 启用 | D4：主数据改由同步定义调度，先停内置任务 fina_event_daily | 财务事件（分红、回购、流通股） | event_fina@1 | 25 17 * * 0-4 | 否 |  | APScheduler 内置任务:fina_event_daily |
| 188 |  | 启用 | D4：主数据改由同步定义调度，先停内置任务 hsgt_daily | 沪深港通资金流 | event_hsgt@1 | 30 17 * * 0-4 | 否 |  | APScheduler 内置任务:hsgt_daily |
| 189 |  | 启用 | D4：主数据改由同步定义调度，先停内置任务 block_trade_daily | 大宗交易 | event_block_trade@1 | 40 17 * * 0-4 | 否 |  | APScheduler 内置任务:block_trade_daily |
| 190 |  | 启用 | D4：主数据改由同步定义调度，先停内置任务 rate_daily | 利率 | event_rate@1 | 45 17 * * 0-4 | 否 |  | APScheduler 内置任务:rate_daily |
| 191 |  | 停用 | D5：A 股日线唯一写入者为盘后增量，本定义保持不启用 | A 股日线条件修复 | conditional_repair@1 | 10 22 * * 0-4 | 否 |  |  |
| 192 |  | 待定 | 与进程内每日质量检查二选一 | 质量闸门 | quality_gate@1 | 30 23 * * * | 否 |  |  |

## 独立采集服务（151）

| 编号 | 决定 | 建议 | 建议理由 | 中文名称 | 任务ID | 触发 | 代码默认启用 | 生产启用 | 重复情况 |
|---|---|---|---|---|---|---|---|---|---|
| 193 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票基本信息、全市场股票列表 | base-equity | 每 1 天 | 是 |  |  |
| 194 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | ETF 基础主档 | base-etf | 每 1 天 | 是 |  |  |
| 195 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 港股基本信息 | base-hk | 每 1 天 | 是 |  |  |
| 196 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 指数基本信息 | base-indexes | 每 1 天 | 是 |  |  |
| 197 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 交易日历（SH） | base-calendar-SH | 每 1 天 | 是 |  |  |
| 198 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 交易日历（SZ） | base-calendar-SZ | 每 1 天 | 是 |  |  |
| 199 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 交易日历（BJ） | base-calendar-BJ | 每 1 天 | 是 |  |  |
| 200 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 交易日历（HK） | base-calendar-HK | 每 1 天 | 是 |  |  |
| 201 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 申万行业分类（SW2014） | base-industry-SW2014 | 每 1 天 | 是 |  |  |
| 202 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 申万行业分类（SW2021） | base-industry-SW2021 | 每 1 天 | 是 |  |  |
| 203 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 行业成分基础数据 | base-industry-members | 每 1 天 | 是 |  |  |
| 204 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 融资融券标的证券日保证金比例 | native-103-broker-rates | 每 12 小时 | 是 |  | APScheduler 内置任务:gov_margin_targets_esg |
| 205 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 融资融券标的详情 | native-104-sse-targets | 每 12 小时 | 是 |  | APScheduler 内置任务:supp_margin_targets_104 |
| 206 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 港股简称变更 | native-174-hk-names | 每 1 天 | 是 |  | APScheduler 内置任务:supp_hk_names_174 |
| 207 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 港股股票转板 | native-175-hk-transfers | 每 1 天 | 是 |  | APScheduler 内置任务:supp_hk_transfers_175 |
| 208 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 港股股本变动 | native-185-hk-shares | 每 12 小时 | 是 |  | APScheduler 内置任务:supp_hk_shares_185 |
| 209 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票实时资金流向 | native-031-whole-market-flow | 每 1 分钟 | 是 |  | APScheduler 内置任务:rt_stock_moneyflow |
| 210 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票ESG综合评级 | native-093-huazheng-latest | 每 1 天 | 是 |  | APScheduler 内置任务:supp_esg_093 |
| 211 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | ETF最新实时日行情 | native-226-sz-fund-realtime | 每 20 秒 | 是 |  | APScheduler 内置任务:rt_sz_etf_iopv |
| 212 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 利润表、利润表（单季度）、杜邦分析、个股财务指标申万行业排名(单季度)、财务衍生指标、财务指标（每股指标）、财务指标（成长能力）、财务指标（盈利能力）、财务指标（营运能力）、财务指标（偿债能力）、财务指标（收现能力）、财务指标（单季度成长能力）、财务衍生指标(单季度)、财务指标（单季度每股指标）、财务指标（单季度盈利能力）、财务指标（单季度营运能力）、财务指标（单季度偿债能力）、财务指标（单季度收现能力）、利润表（时点）、利润表（ttm）、财务指标（ttm偿债能力）、财务指标（ttm盈利能力）、财务衍生指标(ttm)、股票的年度营业收入(成长能力)、股票盈利能力的最新指标、股票盈利能力的历史指标、股票成长能力的最新指标、股票成长能力的历史指标、股票财务实力的最新指标、股票财务实力的历史指标、股票财务实力的扩展历史指标(按季度)、股票估值的最新指标、DCF估值模型结果、股票投资风险、股票基本面分析、股票发展前景、行业预测、行业景气度、分析师行业景气度、指数财务数据、个股一致预期综合指标、一致预期分析师动能 | financial-income | 每 6 小时 | 是 |  |  |
| 213 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 资产负债表、资产负债表（单季度）、杜邦分析、财务衍生指标、财务指标（每股指标）、财务指标（成长能力）、财务指标（盈利能力）、财务指标（营运能力）、财务指标（偿债能力）、财务指标（收现能力）、财务指标（单季度成长能力）、财务衍生指标(单季度)、财务指标（单季度每股指标）、财务指标（单季度盈利能力）、财务指标（单季度营运能力）、财务指标（单季度偿债能力）、财务指标（单季度收现能力）、资产负债表（时点）、资产负债表（ttm）、财务指标（ttm偿债能力）、财务指标（ttm盈利能力）、财务衍生指标(ttm)、股票盈利能力的最新指标、股票盈利能力的历史指标、股票成长能力的最新指标、股票成长能力的历史指标、股票财务实力的最新指标、股票财务实力的历史指标、股票财务实力的扩展历史指标(按季度)、股票估值的最新指标、DCF估值模型结果、股票投资风险、股票基本面分析、股票发展前景、行业景气度、指数财务数据 | financial-bs | 每 6 小时 | 是 |  |  |
| 214 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 现金流表、现金流表（单季度）、杜邦分析、财务衍生指标、财务指标（每股指标）、财务指标（成长能力）、财务指标（盈利能力）、财务指标（营运能力）、财务指标（偿债能力）、财务指标（收现能力）、财务指标（单季度成长能力）、财务衍生指标(单季度)、财务指标（单季度每股指标）、财务指标（单季度盈利能力）、财务指标（单季度营运能力）、财务指标（单季度偿债能力）、财务指标（单季度收现能力）、现金流表（时点）、现金流表（ttm）、财务指标（ttm偿债能力）、财务指标（ttm盈利能力）、财务衍生指标(ttm)、股票盈利能力的最新指标、股票盈利能力的历史指标、股票成长能力的最新指标、股票成长能力的历史指标、股票财务实力的最新指标、股票财务实力的历史指标、股票财务实力的扩展历史指标(按季度)、股票估值的最新指标、DCF估值模型结果、股票投资风险、股票基本面分析、股票发展前景 | financial-cf | 每 6 小时 | 是 |  |  |
| 215 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 杜邦分析、个股财务指标申万行业排名(单季度)、财务衍生指标、财务指标（每股指标）、财务指标（成长能力）、财务指标（盈利能力）、财务指标（营运能力）、财务指标（偿债能力）、财务指标（收现能力）、财务指标（单季度成长能力）、财务衍生指标(单季度)、财务指标（单季度每股指标）、财务指标（单季度盈利能力）、财务指标（单季度营运能力）、财务指标（单季度偿债能力）、财务指标（单季度收现能力）、财务指标（ttm偿债能力）、财务指标（ttm盈利能力）、财务衍生指标(ttm)、股票综合得分、股票盈利能力的最新指标、股票盈利能力的历史指标、股票成长能力的最新指标、股票成长能力的历史指标、股票财务实力的最新指标、股票财务实力的历史指标、股票财务实力的扩展历史指标(按季度)、股票估值的最新指标、股票财务指标的同行业对比、股票财务分项最新评分、DCF估值模型结果、股票投资风险、股票基本面分析、股票发展前景 | financial-indicator | 每 6 小时 | 是 |  |  |
| 216 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 业绩快报 | financial-express | 每 6 小时 | 是 |  |  |
| 217 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 上市公司审计意见 | financial-audit | 每 6 小时 | 是 |  |  |
| 218 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票主营业务与投资主题 | financial-business | 每 6 小时 | 是 |  |  |
| 219 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 资金流向选股 | market-market_moneyflow | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_market_daily；APScheduler 内置任务:mkt_market_limits；APScheduler 内置任务:mkt_market_moneyflow |
| 220 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票未复权日行情、股票前复权日行情、股票强弱与趋向指标、股票日行情指标、股票涨跌停数据、股票摆动与超买超卖指标、股票量价与压力支撑指标、股票成交量指标、股票及所属申万行业区间涨幅、行情技术指标(数据挖掘)、股票技术信号与K线形态筛选、股票解套信号明细、股票解套信号统计 | market-a_daily | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_a_daily；APScheduler 内置任务:mkt_a_factor；APScheduler 内置任务:mkt_industry_daily；APScheduler 内置任务:mkt_industry_members；APScheduler 内置任务:mkt_industry_tree |
| 221 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 市场涨跌分布、每日股票涨跌停列表、资金流向选股 | market-market_daily | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_market_daily；APScheduler 内置任务:mkt_market_limits；APScheduler 内置任务:mkt_market_moneyflow |
| 222 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 市场涨跌分布、每日股票涨跌停列表、资金流向选股 | market-market_limits | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_market_daily；APScheduler 内置任务:mkt_market_limits；APScheduler 内置任务:mkt_market_moneyflow |
| 223 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票估值指标、股票换手率、股票估值的历史指标、行业换手率、行业平均估值指标、股票估值因子 | market-a_daily_basic | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_a_daily_basic；APScheduler 内置任务:mkt_industry_members；APScheduler 内置任务:mkt_industry_tree |
| 224 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票前复权日行情、股票强弱与趋向指标、股票日行情指标、股票涨跌停数据、股票摆动与超买超卖指标、股票量价与压力支撑指标、股票成交量指标、股票及所属申万行业区间涨幅、行情技术指标(数据挖掘)、股票技术信号与K线形态筛选、股票解套信号明细、股票解套信号统计 | market-a_factor | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_a_daily；APScheduler 内置任务:mkt_a_factor；APScheduler 内置任务:mkt_industry_daily；APScheduler 内置任务:mkt_industry_members；APScheduler 内置任务:mkt_industry_tree |
| 225 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 证券特别提示、股票曾用名 | market-stock_names | 每 1 天 | 是 |  |  |
| 226 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票所属公司的基本信息 | market-stock_company | 每 1 天 | 是 |  |  |
| 227 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票日资金流向 | market-stock_moneyflow | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_stock_moneyflow |
| 228 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 龙虎榜上榜股票明细 | market-stock_top | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_stock_top |
| 229 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 龙虎榜营业部交易明细 | market-stock_brokers | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_stock_brokers |
| 230 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票涨跌停数据 | market-stock_limits | 每 6 小时 | 是 |  |  |
| 231 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 港股换手率、港股估值信息 | market-hk_metrics | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_hk_metrics |
| 232 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 港股利润表 | market-hk_income | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_hk_income |
| 233 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 港股资产负债表 | market-hk_balance | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_hk_balance |
| 234 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 港股现金流量表 | market-hk_cashflow | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_hk_cashflow |
| 235 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 高管持股变动明细 | market-stock_executive_changes | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_stock_executive_changes |
| 236 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 公开增发配售结果、股票增发 | market-stock_offerings | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_stock_offerings |
| 237 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 业绩报告披露时间表 | market-stock_disclosure | 每 1 天 | 是 |  | APScheduler 内置任务:mkt_stock_disclosure |
| 238 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 上市公司股东户数 | market-stock_holders | 每 1 天 | 是 |  |  |
| 239 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | A股大宗交易明细 | market-stock_block | 每 6 小时 | 是 |  |  |
| 240 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 融资融券交易明细 | market-stock_margin | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_stock_margin |
| 241 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 融资融券市场每日度统计 | market-market_margin | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_market_margin |
| 242 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 公司管理层名录、董事长与总经理变更 | market-stock_managers | 每 1 天 | 是 |  | APScheduler 内置任务:mkt_stock_managers |
| 243 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票前复权因子、公司分红派息信息 | market-stock_dividend | 每 1 天 | 是 |  | APScheduler 内置任务:mkt_stock_dividend |
| 244 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 公司十大股东、机构持股统计 | market-stock_float_holders | 每 1 天 | 是 |  | APScheduler 内置任务:mkt_stock_float_holders；APScheduler 内置任务:mkt_stock_major_holders |
| 245 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股权质押明细 | market-stock_pledges | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_stock_pledges |
| 246 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股份回购 | market-stock_repurchase | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_stock_repurchase |
| 247 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 机构调研活动明细 | market-stock_research | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_stock_research |
| 248 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票及所属申万行业区间涨幅、沪深京股票及关联的板块最新实时日行情、股票所属行业、行业的最新实时日行情、行业的最新实时日行情V2、行业历史日行情、行业及关联成分股的最新实时日行情、行业换手率、行业行情统计、行业平均估值指标、行业超额收益、行业列表、行业财务指标概览、行业财务数据(ttm)、财务指标（偿债能力）、行业轮动因子、指数样本、指数行业暴露 | market-industry_tree | 每 1 天 | 是 |  | APScheduler 内置任务:mkt_a_daily；APScheduler 内置任务:mkt_a_daily_basic；APScheduler 内置任务:mkt_a_factor；APScheduler 内置任务:mkt_index_daily；APScheduler 内置任务:mkt_index_weights；APScheduler 内置任务:mkt_industry_daily；APScheduler 内置任务:mkt_industry_members；APScheduler 内置任务:mkt_industry_tree；APScheduler 内置任务:mkt_market_daily；APScheduler 内置任务:mkt_market_limits |
| 249 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票所属概念、概念列表 | market-concept_tree | 每 1 天 | 是 |  |  |
| 250 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票所属概念 | market-stock_concepts | 每 1 天 | 是 |  |  |
| 251 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票及所属申万行业区间涨幅、行业历史日行情、行业行情统计、行业超额收益、行业轮动因子 | market-industry_daily | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_a_daily；APScheduler 内置任务:mkt_a_factor；APScheduler 内置任务:mkt_index_daily；APScheduler 内置任务:mkt_industry_daily；APScheduler 内置任务:mkt_industry_members；APScheduler 内置任务:mkt_industry_tree；APScheduler 内置任务:mkt_market_daily；APScheduler 内置任务:mkt_market_limits |
| 252 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票及所属申万行业区间涨幅、沪深京股票及关联的板块最新实时日行情、股票所属行业、行业及关联成分股的最新实时日行情、行业换手率、行业平均估值指标、行业财务指标概览、行业财务数据(ttm)、财务指标（偿债能力）、行业轮动因子、指数样本、指数行业暴露 | market-industry_members | 每 1 天 | 是 |  | APScheduler 内置任务:mkt_a_daily；APScheduler 内置任务:mkt_a_daily_basic；APScheduler 内置任务:mkt_a_factor；APScheduler 内置任务:mkt_index_weights；APScheduler 内置任务:mkt_industry_daily；APScheduler 内置任务:mkt_industry_members；APScheduler 内置任务:mkt_industry_tree；APScheduler 内置任务:mkt_market_daily；APScheduler 内置任务:mkt_market_limits |
| 253 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 指数基本信息 | market-index_master | 每 1 天 | 是 |  |  |
| 254 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 行业超额收益、指数历史日行情、指数行情技术指标、指数区间涨幅、指数量价与压力支撑指标、指数摆动与超买超卖指标、指数强弱与趋向指标 | market-index_daily | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_index_daily；APScheduler 内置任务:mkt_industry_daily；APScheduler 内置任务:mkt_industry_tree |
| 255 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 指数估值信息 | market-index_valuation | 每 6 小时 | 是 |  |  |
| 256 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 港股前复权日行情、港股区间涨跌幅、港股强弱及趋向指标、港股摆动及超买超卖指标、港股量价与压力支撑指标 | market-hk_daily | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_hk_daily；APScheduler 内置任务:mkt_hk_factor |
| 257 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 港股前复权日行情、港股区间涨跌幅、港股强弱及趋向指标、港股摆动及超买超卖指标、港股量价与压力支撑指标 | market-hk_factor | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_hk_daily；APScheduler 内置任务:mkt_hk_factor |
| 258 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 沪深京最新实时日行情、沪深京股票及关联的板块最新实时日行情、沪深京最新实时扩展日行情、行业及关联成分股的最新实时日行情 | market-rt_stock | 每 1 分钟 | 是 |  | APScheduler 内置任务:rt_a_stock_feed |
| 259 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 指数最新实时日行情 | market-rt_index | 每 1 分钟 | 是 |  | APScheduler 内置任务:rt_index_feed |
| 260 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 沪深京股票及关联的板块最新实时日行情、行业的最新实时日行情、行业的最新实时日行情V2、行业及关联成分股的最新实时日行情 | market-rt_industry | 每 1 分钟 | 是 |  | APScheduler 内置任务:rt_industry_feed |
| 261 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股票趋势结构筛选、股票价格形态筛选、股票量价信号筛选 | market-daily-screen | 每 6 小时 | 是 |  | APScheduler 内置任务:eod_daily_screens |
| 262 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 指数行业暴露 | market-index_weights | 每 6 小时 | 是 |  | APScheduler 内置任务:mkt_index_weights；APScheduler 内置任务:mkt_industry_members；APScheduler 内置任务:mkt_industry_tree |
| 263 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 公司分红派息信息 | market-hk_dividends | 每 1 天 | 是 |  | APScheduler 内置任务:mkt_hk_dividends |
| 264 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 上市公司违规处罚 | market-issuer_event_95 | 每 6 小时 | 是 |  |  |
| 265 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 上市公司重大合同 | market-issuer_event_96 | 每 6 小时 | 是 |  |  |
| 266 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 上市公司的诉讼仲裁 | market-issuer_event_98 | 每 6 小时 | 是 |  |  |
| 267 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 公司关联交易明细 | market-issuer_event_108 | 每 6 小时 | 是 |  |  |
| 268 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 股权冻结明细 | market-issuer_event_117 | 每 6 小时 | 是 |  |  |
| 269 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 公司吸收合并 | market-issuer_event_120 | 每 6 小时 | 是 |  |  |
| 270 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 要约收购 | market-issuer_event_121 | 每 6 小时 | 是 |  |  |
| 271 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 机构持股统计 | market-stock_major_holders | 每 1 天 | 是 |  | APScheduler 内置任务:mkt_stock_float_holders；APScheduler 内置任务:mkt_stock_major_holders |
| 272 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 主要供应商及客户情况、上市公司违规处罚、上市公司重大合同、上市公司的诉讼仲裁、公司关联交易明细、配股发行信息、配股认购结果、公司股本变动、股权冻结明细、公司吸收合并、要约收购、上市公司的公告、上市公司的公告原文、公告向量搜索、上市公司经营评述 | market-announcement-catalog | 每 1 天 | 是 |  |  |
| 273 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 主要供应商及客户情况 | market-issuer_event_63 | 每 6 小时 | 是 |  |  |
| 274 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 行业预测、分析师行业景气度、个股一致预期综合指标、一致预期分析师动能、个股一致预期数据、证券投资评级 | market-stock_forecasts | 每 6 小时 | 是 |  |  |
| 275 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 配股发行信息 | market-issuer-event-109 | 每 6 小时 | 是 |  |  |
| 276 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 配股认购结果 | market-issuer-event-112 | 每 6 小时 | 是 |  |  |
| 277 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 公司股本变动 | market-issuer-event-114 | 每 6 小时 | 是 |  |  |
| 278 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 行业预测 | market-aggregate-125 | 每 6 小时 | 是 |  |  |
| 279 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 行业概念映射 | market-aggregate-144 | 每 6 小时 | 是 |  |  |
| 280 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 行业景气度 | market-aggregate-145 | 每 6 小时 | 是 |  |  |
| 281 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 分析师行业景气度 | market-aggregate-146 | 每 6 小时 | 是 |  |  |
| 282 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 指数财务数据 | market-aggregate-159 | 每 6 小时 | 是 |  |  |
| 283 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 基金未复权日行情、基金前复权日行情、基金技术指标、基金强弱与趋向指标、基金摆动与超买超卖指标、基金量价与压力支撑指标、基金融资融券交易明细、基金的现任基金经理及回报 | market-etf_daily | 每 6 小时 | 是 |  |  |
| 284 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 基金前复权日行情 | market-etf_factor | 每 6 小时 | 是 |  |  |
| 285 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 概念与ETF映射 | market-cls-membership | 每 1 天 | 是 |  |  |
| 286 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 概念的最新实时日行情、概念的最新实时日行情V2、概念及关联成分股的最新实时日行情 | market-cls-plate | 每 1 分钟 | 是 |  |  |
| 287 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 城乡社会消费品零售总额指标 | native-192 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_retail_192 |
| 288 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 固定资产投资指标 | native-194 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_fai_194 |
| 289 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 货物贸易指标 | native-195 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_goods_trade_195 |
| 290 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 财政支出指标 | native-197 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_fiscal_197 |
| 291 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 房地产投资指标 | native-198 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_real_estate_198 |
| 292 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 人民币信贷收支指标 | native-199 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_rmb_credit_199 |
| 293 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | BPM6国际收支 | native-201 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_bpm6_201 |
| 294 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 就业与社会保险 | native-205 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_employment_205 |
| 295 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 场内基金资金流向 | native-209 | 每 1 小时 | 是 |  | APScheduler 内置任务:supp_etf_flow_209 |
| 296 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 全球权益市场估值指标 | native-210 | 每 1 小时 | 是 |  | APScheduler 内置任务:supp_equity_pe_210 |
| 297 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 外资买入美国债券 | native-211 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_tic_211 |
| 298 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | WSTS半导体销售 | native-213 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_wsts_213 |
| 299 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 德国10年实际收益率 | native-214 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_bundesbank_214 |
| 300 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | EIA月度原油产量 | native-215 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_eia_crude_215 |
| 301 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | EIA月度STEO能源 | native-216 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_eia_steo_216 |
| 302 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 贸易加权有效汇率 | native-212-CA | 每 1 天 | 是 |  | APScheduler 内置任务:supp_bis_212 |
| 303 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 贸易加权有效汇率 | native-212-SE | 每 1 天 | 是 |  | APScheduler 内置任务:supp_bis_212 |
| 304 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 上市公司的公告原文、公告向量搜索、上市公司经营评述 | native-169 | 每 1 天 | 是 |  |  |
| 305 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 社融规模存量 | native-190 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_sf_stock_190 |
| 306 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 货币市场质押式回购指标 | native-191 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_repo_191 |
| 307 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 人民币汇率查询 | native-193 | 每 30 分钟 | 是 |  | APScheduler 内置任务:supp_cfets_193 |
| 308 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 社会融资规模增量指标 | native-196 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_sf_flow_196 |
| 309 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 多期限DR资金利率 | native-200 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_dr_200 |
| 310 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | EIA周度炼厂开工率 | native-218 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_eia_refinery_218 |
| 311 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | EIA周度库存 | native-219 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_eia_stocks_219 |
| 312 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | WTI原油价格 | native-220 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_wti_220 |
| 313 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 上市公司互动问答 | native-221 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_consultations_221 |
| 314 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 证券基础信息(产业链） | native-276 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_sec_basic_276 |
| 315 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 行业信息(产业链） | native-277 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_industry_277 |
| 316 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 公司的主营产品 | native-281 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_main_products_281 |
| 317 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 期货分钟行情 | native-286 | 每 30 分钟 | 是 |  | APScheduler 内置任务:supp_fut_mins_286 |
| 318 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 上期所金属库存日报 | native-287 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_shfe_wsr_287 |
| 319 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 债券基础信息 | native-291 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_cb_basic_291 |
| 320 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 现货每日行情 | native-299 | 每 1 天 | 是 |  | APScheduler 内置任务:supp_spot_fx_299 |
| 321 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 实体的相关新闻、研究报告、研究机构列表、研报舆情、股票研报预测评级、股票研报预测评级变动 | native-research-metadata | 每 1 天 | 是 |  |  |
| 322 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 研报向量搜索 | native-research-pdf | 每 1 天 | 是 |  |  |
| 323 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 新闻与资讯、实体的相关新闻 | native-news-rolling | 每 1 分钟 | 是 |  | APScheduler 内置任务:text_news_rolling |
| 324 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 供应链产品信息、产业链关系、公司相关产业链图谱 | native-issuer-chain | 每 1 天 | 是 |  |  |
| 325 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | LME金属库存 | native-lme-closing-stock | 每 1 天 | 是 |  | APScheduler 内置任务:supp_lme_289 |
| 326 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 可转债基础信息 | cb-master | 每 6 小时 | 是 |  |  |
| 327 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 发债企业基本信息 | bond-issuers | 每 1 天 | 是 |  |  |
| 328 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 债券票面利率历史 | cb-coupons | 每 6 小时 | 是 |  |  |
| 329 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 债券信用评级历史 | cb-ratings | 每 6 小时 | 是 |  |  |
| 330 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 可转债日行情、可转债估值指标 | cb-daily | 每 6 小时 | 是 |  |  |
| 331 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 上期所金属库存周报 | shfe-weekly-inventory | 每 1 天 | 是 |  |  |
| 332 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 债券久期估值 | cfets-public-valuation | 每 6 小时 | 是 |  | APScheduler 内置任务:eod_cb_and_tail_daily |
| 333 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 可转债发行预案 | cb-initial-proposals | 每 1 天 | 是 |  |  |
| 334 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 国债收益率、债券收益率曲线 | base-economy-yield-curve | 每 1 天 | 是 |  | APScheduler 内置任务:macro_economy_curves |
| 335 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 货币供应量 | base-economy-money | 每 1 天 | 是 |  |  |
| 336 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | SHIBOR利率 | base-economy-shibor | 每 1 天 | 是 |  |  |
| 337 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | AA+中短期票据收益率 | base-economy-credit-note | 每 1 天 | 是 |  |  |
| 338 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 国开债收益率 | base-economy-cdb | 每 1 天 | 是 |  |  |
| 339 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 制造业PMI | base-economy-pmi | 每 1 天 | 是 |  |  |
| 340 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 居民消费价格指数 | base-economy-cpi | 每 1 天 | 是 |  |  |
| 341 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 工业出厂价格分类指数 | base-economy-ppi | 每 1 天 | 是 |  |  |
| 342 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | FRED美国宏观指标 | base-economy-fred | 每 1 天 | 是 |  |  |
| 343 |  | 保留 | D1：开放平台产品统一由独立采集服务调度 | 债券收益率曲线 | base-economy-us-yield-curve | 每 1 天 | 是 |  |  |

## 系统 crontab（9）

| 编号 | 决定 | 建议 | 建议理由 | 中文名称 | 任务ID | 触发 | 代码默认启用 | 生产启用 | 重复情况 |
|---|---|---|---|---|---|---|---|---|---|
| 344 |  | 保留 | Agent 任务，不在 fin-data 调度器内 | 黄金跟踪 Agent 日报 | line29 | 0 8 * * 1-5 | 是 |  |  |
| 345 |  | 保留 | Agent 任务，不在 fin-data 调度器内 | 黄金盘中 Agent（盘前） | line30 | 30 8 * * 1-5 | 是 |  |  |
| 346 |  | 保留 | Agent 任务，不在 fin-data 调度器内 | 黄金盘中 Agent（午后） | line31 | 30 14 * * 1-5 | 是 |  |  |
| 347 |  | 保留 | Agent 任务，不在 fin-data 调度器内 | 黄金盘中 Agent（晚间） | line32 | 30 20 * * 1-5 | 是 |  |  |
| 348 |  | 保留 |  | Yahoo 缓存预热（MySQL 不可写时的 SQLite 兜底） | line42 | 0 6 * * 2-6 | 是 |  |  |
| 349 |  | 迁出 | iFund 任务，应由 iFund 自己的部署调度 | iFund 季度持仓同步 | line44 | 0 8 * * * | 是 |  |  |
| 350 |  | 迁出 | iFund 任务，应由 iFund 自己的部署调度 | iFund 基金净值同步（晚轮） | line45 | 0 20 * * 1-5 | 是 |  |  |
| 351 |  | 迁出 | iFund 任务，应由 iFund 自己的部署调度 | iFund 基金净值同步（早轮） | line46 | 0 8 * * 2-6 | 是 |  |  |
| 352 |  | 迁出 | iFund 任务，应由 iFund 自己的部署调度 | iFund 基金净值同步（午轮） | line47 | 0 12 * * 2-6 | 是 |  |  |

## systemd 单元（4）

| 编号 | 决定 | 建议 | 建议理由 | 中文名称 | 任务ID | 触发 | 代码默认启用 | 生产启用 | 重复情况 |
|---|---|---|---|---|---|---|---|---|---|
| 353 |  | 保留 |  | 港股实时快照（5 秒循环） | fin-data-rt-hk-snapshot | 常驻循环 |  |  |  |
| 354 |  | 保留 |  | A 股 / ETF IOPV / 申万实时快照（1 分钟循环） | fin-data-rt-snapshot-minute | 常驻循环 |  |  |  |
| 355 |  | 保留 |  | 窗口因子日终预热 | fin-data-window-factors | Mon-Fri *-*-* 20:15:00 |  |  |  |
| 356 |  | 保留 |  | 贵金属日度采集 | fin-data-metals | Mon..Fri *-*-* 18:16:00 Asia/Shanghai |  |  |  |
