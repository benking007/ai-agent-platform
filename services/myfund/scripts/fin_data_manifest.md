# Tushare → fin-data 端点权威清单（生成器稳定输入）

> 生成/核验日期：2026-09-07（Asia/Shanghai）
> 本文件由 generate_fin_data_index.py 从已审查的 243 项清单净化生成。

| # | 分类 | doc_id | Tushare 接口 | fin-data 路径 | 策略 | 新增 | 可用性/降级 | 验证状态 |
| ---: | --- | ---: | --- | --- | --- | :---: | --- | --- |
| 1 | 股票数据 / 基础数据 | - | `pro.stock_basic`（股票列表） | `GET /api/v1/tushare/stock/basic` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 2 | 股票数据 / 基础数据 | - | `pro.stk_premarket`（每日股本（盘前）） | `GET /api/v1/tushare/stock/premarket` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 3 | 股票数据 / 基础数据 | - | `pro.trade_cal`（交易日历） | `GET /api/v1/tushare/stock/trade-cal` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 4 | 股票数据 / 基础数据 | - | `pro.stock_st`（ST股票列表） | `GET /api/v1/tushare/stock/st-list` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 5 | 股票数据 / 基础数据 | - | `pro.st`（ST风险警示板股票） | `GET /api/v1/tushare/raw/st` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 6 | 股票数据 / 基础数据 | - | `pro.stock_hsgt`（沪深港通股票列表） | `GET /api/v1/tushare/flow/hsgt/list` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 7 | 股票数据 / 基础数据 | - | `pro.namechange`（股票曾用名） | `GET /api/v1/tushare/stock/namechange` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 8 | 股票数据 / 基础数据 | - | `pro.stock_company`（上市公司基本信息） | `GET /api/v1/tushare/stock/company` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 9 | 股票数据 / 基础数据 | - | `pro.stk_managers`（上市公司管理层） | `GET /api/v1/tushare/stock/managers` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 10 | 股票数据 / 基础数据 | - | `pro.stk_rewards`（管理层薪酬和持股） | `GET /api/v1/tushare/raw/stk_rewards` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 11 | 股票数据 / 基础数据 | - | `pro.bse_mapping`（北交所新旧代码对照） | `GET /api/v1/tushare/raw/bse_mapping` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 12 | 股票数据 / 基础数据 | - | `pro.new_share`（IPO新股上市） | `GET /api/v1/tushare/raw/new_share` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 13 | 股票数据 / 基础数据 | - | `pro.bak_basic`（股票历史列表） | `GET /api/v1/tushare/raw/bak_basic` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 14 | 股票数据 / 行情数据 | - | `pro.daily`（历史日线） | `GET /api/v1/tushare/stock/quote/daily` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 15 | 股票数据 / 行情数据 | - | `pro.stk_mins`（历史分钟） | `GET /api/v1/tushare/etf/min` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 16 | 股票数据 / 行情数据 | - | `pro.weekly`（周线行情） | `GET /api/v1/tushare/raw/weekly` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 17 | 股票数据 / 行情数据 | - | `pro.monthly`（月线行情） | `GET /api/v1/tushare/raw/monthly` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 18 | 股票数据 / 行情数据 | - | `pro.stk_weekly_monthly`（周/月线行情(每日更新)） | `GET /api/v1/tushare/stock/quote/monthly`<br>`GET /api/v1/tushare/stock/quote/weekly` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 19 | 股票数据 / 行情数据 | - | `pro.stk_week_month_adj`（周/月线复权行情(每日更新)） | `GET /api/v1/tushare/stock/quote/monthly-adj`<br>`GET /api/v1/tushare/stock/quote/weekly-adj` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 20 | 股票数据 / 行情数据 | - | `pro.adj_factor`（复权因子） | `GET /api/v1/tushare/stock/quote/adj-factor` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 21 | 股票数据 / 行情数据 | - | `pro.daily_basic`（每日指标） | `GET /api/v1/tushare/stock/daily-basic` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 22 | 股票数据 / 行情数据 | - | `pro.pro_bar`（通用行情接口） | `GET /api/v1/tushare/raw/pro_bar` | - | - | 非Pro方法；501+替代端点 | 已审查 |
| 23 | 股票数据 / 行情数据 | - | `pro.stk_limit`（每日涨跌停价格） | `GET /api/v1/tushare/stock/limit/price` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 24 | 股票数据 / 行情数据 | - | `pro.suspend_d`（每日停复牌信息） | `GET /api/v1/tushare/stock/suspend` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 25 | 股票数据 / 行情数据 | - | `pro.hsgt_top10`（沪深股通十大成交股） | `GET /api/v1/tushare/flow/hsgt/top10` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 26 | 股票数据 / 行情数据 | - | `pro.bak_daily`（备用行情） | `GET /api/v1/tushare/raw/bak_daily` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 27 | 股票数据 / 财务数据 | - | `pro.income`（利润表） | `GET /api/v1/tushare/fina/income` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 28 | 股票数据 / 财务数据 | - | `pro.balancesheet`（资产负债表） | `GET /api/v1/tushare/fina/balancesheet` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 29 | 股票数据 / 财务数据 | - | `pro.cashflow`（现金流量表） | `GET /api/v1/tushare/fina/cashflow` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 30 | 股票数据 / 财务数据 | - | `pro.forecast`（业绩预告） | `GET /api/v1/tushare/fina/forecast` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 31 | 股票数据 / 财务数据 | - | `pro.express`（业绩快报） | `GET /api/v1/tushare/fina/express` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 32 | 股票数据 / 财务数据 | - | `pro.dividend`（分红送股数据） | `GET /api/v1/tushare/fina/dividend` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 33 | 股票数据 / 财务数据 | - | `pro.fina_indicator`（财务指标数据） | `GET /api/v1/tushare/fina/indicator` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 34 | 股票数据 / 财务数据 | - | `pro.fina_audit`（财务审计意见） | `GET /api/v1/tushare/fina/audit` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 35 | 股票数据 / 财务数据 | - | `pro.fina_mainbz`（主营业务构成） | `GET /api/v1/tushare/fina/mainbz` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 36 | 股票数据 / 财务数据 | - | `pro.disclosure_date`（财报披露日期表） | `GET /api/v1/tushare/fina/disclosure-date` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 37 | 股票数据 / 参考数据 | - | `pro.stk_shock`（个股异常波动） | `GET /api/v1/tushare/raw/stk_shock` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 38 | 股票数据 / 参考数据 | - | `pro.stk_high_shock`（个股严重异常波动） | `GET /api/v1/tushare/raw/stk_high_shock` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 39 | 股票数据 / 参考数据 | - | `pro.stk_alert`（交易所重点提示证券） | `GET /api/v1/tushare/raw/stk_alert` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 40 | 股票数据 / 参考数据 | - | `pro.top10_holders`（前十大股东） | `GET /api/v1/tushare/raw/top10_holders` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 41 | 股票数据 / 参考数据 | - | `pro.top10_floatholders`（前十大流通股东） | `GET /api/v1/tushare/raw/top10_floatholders` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 42 | 股票数据 / 参考数据 | - | `pro.pledge_stat`（股权质押统计数据） | `GET /api/v1/tushare/fina/pledge-stat` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 43 | 股票数据 / 参考数据 | - | `pro.pledge_detail`（股权质押明细数据） | `GET /api/v1/tushare/fina/pledge-detail` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 44 | 股票数据 / 参考数据 | - | `pro.repurchase`（股票回购） | `GET /api/v1/tushare/fina/repurchase` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 45 | 股票数据 / 参考数据 | - | `pro.share_float`（限售股解禁） | `GET /api/v1/tushare/fina/share-float` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 46 | 股票数据 / 参考数据 | - | `pro.block_trade`（大宗交易） | `GET /api/v1/tushare/flow/block-trade` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 47 | 股票数据 / 参考数据 | - | `pro.stk_account`（股票开户数据（停）） | `GET /api/v1/tushare/raw/stk_account` | - | - | 官方停更；历史查询+warning | 已审查 |
| 48 | 股票数据 / 参考数据 | - | `pro.stk_account_old`（股票开户数据（旧）） | `GET /api/v1/tushare/raw/stk_account_old` | - | - | 官方停更；历史查询+warning | 已审查 |
| 49 | 股票数据 / 参考数据 | - | `pro.stk_holdernumber`（股东人数） | `GET /api/v1/tushare/fina/holdernumber` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 50 | 股票数据 / 参考数据 | - | `pro.stk_holdertrade`（股东增减持） | `GET /api/v1/tushare/raw/stk_holdertrade` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 51 | 股票数据 / 特色数据 | - | `pro.report_rc`（券商盈利预测数据） | `GET /api/v1/tushare/raw/report_rc` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 52 | 股票数据 / 特色数据 | - | `pro.cyq_perf`（每日筹码及胜率） | `GET /api/v1/tushare/stock/cyq/perf` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 53 | 股票数据 / 特色数据 | - | `pro.cyq_chips`（每日筹码分布） | `GET /api/v1/tushare/stock/cyq/chips` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 54 | 股票数据 / 特色数据 | - | `pro.stk_factor`（股票技术面因子） | `GET /api/v1/tushare/stock/quote/factor` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 55 | 股票数据 / 特色数据 | - | `pro.stk_factor_pro`（股票技术面因子(专业版）） | `GET /api/v1/tushare/stock/quote/factor-pro` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 56 | 股票数据 / 特色数据 | - | `pro.stk_auction_o`（股票开盘集合竞价数据） | `GET /api/v1/tushare/stock/auction/open` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 57 | 股票数据 / 特色数据 | - | `pro.stk_auction_c`（股票收盘集合竞价数据） | `GET /api/v1/tushare/stock/auction/close` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 58 | 股票数据 / 特色数据 | - | `pro.stk_nineturn`（神奇九转指标） | `GET /api/v1/tushare/raw/stk_nineturn` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 59 | 股票数据 / 特色数据 | - | `pro.stk_ah_comparison`（AH股比价） | `GET /api/v1/tushare/raw/stk_ah_comparison` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 60 | 股票数据 / 特色数据 | - | `pro.stk_surv`（机构调研数据） | `GET /api/v1/tushare/raw/stk_surv` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 61 | 股票数据 / 特色数据 | - | `pro.broker_recommend`（券商月度金股） | `GET /api/v1/tushare/raw/broker_recommend` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 62 | 股票数据 / 两融及转融通 | - | `pro.margin`（融资融券交易汇总） | `GET /api/v1/tushare/flow/margin` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 63 | 股票数据 / 两融及转融通 | - | `pro.margin_detail`（融资融券交易明细） | `GET /api/v1/tushare/flow/margin-detail` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 64 | 股票数据 / 两融及转融通 | - | `pro.margin_secs`（融资融券标的（盘前）） | `GET /api/v1/tushare/flow/margin-secs` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 65 | 股票数据 / 两融及转融通 | - | `pro.slb_sec`（转融券交易汇总(停）） | `GET /api/v1/tushare/raw/slb_sec` | - | - | 官方停更；历史查询+warning | 已审查 |
| 66 | 股票数据 / 两融及转融通 | - | `pro.slb_len`（转融资交易汇总） | `GET /api/v1/tushare/flow/slb` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 67 | 股票数据 / 两融及转融通 | - | `pro.slb_sec_detail`（转融券交易明细(停）） | `GET /api/v1/tushare/raw/slb_sec_detail` | - | - | 官方停更；历史查询+warning | 已审查 |
| 68 | 股票数据 / 两融及转融通 | - | `pro.slb_len_mm`（做市借券交易汇总(停）） | `GET /api/v1/tushare/raw/slb_len_mm` | - | - | 官方停更；历史查询+warning | 已审查 |
| 69 | 股票数据 / 资金流向数据 | - | `pro.moneyflow`（个股资金流向） | `GET /api/v1/tushare/raw/moneyflow` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 70 | 股票数据 / 资金流向数据 | - | `pro.moneyflow_ths`（个股资金流向（THS）） | `GET /api/v1/tushare/raw/moneyflow_ths` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 71 | 股票数据 / 资金流向数据 | - | `pro.moneyflow_dc`（个股资金流向（DC）） | `GET /api/v1/tushare/raw/moneyflow_dc` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 72 | 股票数据 / 资金流向数据 | - | `pro.moneyflow_cnt_ths`（板块资金流向（THS)） | `GET /api/v1/tushare/raw/moneyflow_cnt_ths` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 73 | 股票数据 / 资金流向数据 | - | `pro.moneyflow_ind_ths`（行业资金流向（THS）） | `GET /api/v1/tushare/raw/moneyflow_ind_ths` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 74 | 股票数据 / 资金流向数据 | - | `pro.moneyflow_ind_dc`（板块资金流向（DC）） | `GET /api/v1/tushare/raw/moneyflow_ind_dc` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 75 | 股票数据 / 资金流向数据 | - | `pro.moneyflow_mkt_dc`（大盘资金流向（DC）） | `GET /api/v1/tushare/raw/moneyflow_mkt_dc` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 76 | 股票数据 / 打板专题数据 | - | `pro.top_list`（龙虎榜每日统计单） | `GET /api/v1/tushare/flow/top-list` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 77 | 股票数据 / 打板专题数据 | - | `pro.top_inst`（龙虎榜机构交易单） | `GET /api/v1/tushare/flow/top-inst` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 78 | 股票数据 / 打板专题数据 | - | `pro.limit_list_ths`（THS涨跌停榜单） | `GET /api/v1/tushare/stock/limit/ths` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 79 | 股票数据 / 打板专题数据 | - | `pro.limit_list_d`（涨跌停和炸板数据） | `GET /api/v1/tushare/stock/limit/list` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 80 | 股票数据 / 打板专题数据 | - | `pro.limit_step`（涨停股票连板天梯） | `GET /api/v1/tushare/stock/limit/step` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 81 | 股票数据 / 打板专题数据 | - | `pro.limit_cpt_list`（涨停最强板块统计） | `GET /api/v1/tushare/stock/limit/cpt` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 82 | 股票数据 / 打板专题数据 | - | `pro.ths_index`（THS概念板块分类） | `GET /api/v1/tushare/raw/ths_index` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 83 | 股票数据 / 打板专题数据 | - | `pro.ths_daily`（THS概念板块行情） | `GET /api/v1/tushare/index/sector/ths` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 84 | 股票数据 / 打板专题数据 | - | `pro.ths_member`（THS概念板块成分） | `GET /api/v1/tushare/raw/ths_member` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 85 | 股票数据 / 打板专题数据 | - | `pro.dc_index`（DC概念板块分类） | `GET /api/v1/tushare/raw/dc_index` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 86 | 股票数据 / 打板专题数据 | - | `pro.dc_member`（DC概念板块成分） | `GET /api/v1/tushare/raw/dc_member` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 87 | 股票数据 / 打板专题数据 | - | `pro.dc_daily`（DC概念板块行情） | `GET /api/v1/tushare/index/sector/dc` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 88 | 股票数据 / 打板专题数据 | - | `pro.stk_auction`（开盘竞价成交（当日）） | `GET /api/v1/tushare/raw/stk_auction` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 89 | 股票数据 / 打板专题数据 | - | `pro.hm_list`（市场游资最全名录） | `GET /api/v1/tushare/raw/hm_list` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 90 | 股票数据 / 打板专题数据 | - | `pro.hm_detail`（游资交易每日明细） | `GET /api/v1/tushare/flow/hm-detail` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 91 | 股票数据 / 打板专题数据 | - | `pro.ths_hot`（THS热榜） | `GET /api/v1/tushare/raw/ths_hot` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 92 | 股票数据 / 打板专题数据 | - | `pro.dc_hot`（DC热榜） | `GET /api/v1/tushare/raw/dc_hot` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 93 | 股票数据 / 打板专题数据 | - | `pro.tdx_index`（TDX概念板块分类） | `GET /api/v1/tushare/raw/tdx_index` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 94 | 股票数据 / 打板专题数据 | - | `pro.tdx_member`（TDX概念板块成分） | `GET /api/v1/tushare/raw/tdx_member` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 95 | 股票数据 / 打板专题数据 | - | `pro.tdx_daily`（TDX概念板块行情） | `GET /api/v1/tushare/raw/tdx_daily` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 96 | 股票数据 / 打板专题数据 | - | `pro.kpl_list`（榜单数据（KP）） | `GET /api/v1/tushare/raw/kpl_list` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 97 | 股票数据 / 打板专题数据 | - | `pro.kpl_concept_cons`（题材成分（KP）） | `GET /api/v1/tushare/raw/kpl_concept_cons` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 98 | 股票数据 / 打板专题数据 | - | `pro.dc_concept`（题材数据（DC）） | `GET /api/v1/tushare/raw/dc_concept` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 99 | 股票数据 / 打板专题数据 | - | `pro.dc_concept_cons`（题材成分（DC）） | `GET /api/v1/tushare/raw/dc_concept_cons` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 100 | ETF专题 | - | `pro.etf_basic`（ETF基本信息） | `GET /api/v1/tushare/etf/basic` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 101 | ETF专题 | - | `pro.etf_index`（ETF跟踪指数） | `GET /api/v1/tushare/etf/index` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 102 | ETF专题 | - | `pro.etf_mins`（ETF历史分钟） | `GET /api/v1/tushare/raw/etf_mins` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 103 | ETF专题 | - | `pro.fund_daily`（ETF日线行情） | `GET /api/v1/tushare/etf/daily` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 104 | ETF专题 | - | `pro.fund_adj`（ETF复权因子） | `GET /api/v1/tushare/etf/adj` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 105 | ETF专题 | - | `pro.etf_share_size`（ETF份额规模） | `GET /api/v1/tushare/etf/share-size` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 106 | ETF专题 | - | `pro.etf_sh_cons`（每日篮子组合(沪市PCF）） | `GET /api/v1/tushare/raw/etf_sh_cons` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 107 | ETF专题 | - | `pro.etf_sz_cons`（每日篮子组合(深市PCF）） | `GET /api/v1/tushare/raw/etf_sz_cons` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 108 | ETF专题 | - | `pro.rt_etf_sz_iopv`（ETF实时参考） | `GET /api/v1/tushare/raw/rt_etf_sz_iopv` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 109 | ETF专题 | - | `pro.idx_anns`（指数公司公告） | `GET /api/v1/tushare/raw/idx_anns` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 110 | 指数专题 | - | `pro.index_basic`（指数基本信息） | `GET /api/v1/tushare/index/basic` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 111 | 指数专题 | - | `pro.index_daily`（指数日线行情） | `GET /api/v1/tushare/index/quote/daily` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 112 | 指数专题 | - | `pro.rt_idx_k`（指数实时日线） | `GET /api/v1/tushare/index/quote/realtime` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 113 | 指数专题 | - | `pro.rt_idx_min`（指数实时分钟） | `GET /api/v1/tushare/raw/rt_idx_min` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 114 | 指数专题 | - | `pro.index_weekly`（指数周线行情） | `GET /api/v1/tushare/index/quote/weekly` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 115 | 指数专题 | - | `pro.idx_mins`（指数历史分钟） | `GET /api/v1/tushare/raw/idx_mins` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 116 | 指数专题 | - | `pro.index_monthly`（指数月线行情） | `GET /api/v1/tushare/index/quote/monthly` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 117 | 指数专题 | - | `pro.index_weight`（指数成分和权重） | `GET /api/v1/tushare/index/weight` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 118 | 指数专题 | - | `pro.index_dailybasic`（大盘指数每日指标） | `GET /api/v1/tushare/stock/index-daily-basic` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 119 | 指数专题 | - | `pro.index_classify`（申万行业分类） | `GET /api/v1/tushare/index/classify` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 120 | 指数专题 | - | `pro.index_member_all`（申万行业成分（分级）） | `GET /api/v1/tushare/index/member/sw` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 121 | 指数专题 | - | `pro.sw_daily`（申万日线行情） | `GET /api/v1/tushare/index/sector/sw` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 122 | 指数专题 | - | `pro.rt_sw_k`（申万实时行情） | `GET /api/v1/tushare/raw/rt_sw_k` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 123 | 指数专题 | - | `pro.sw_mins`（SW历史分钟） | `GET /api/v1/tushare/raw/sw_mins` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 124 | 指数专题 | - | `pro.ci_index_member`（中信行业成分） | `GET /api/v1/tushare/index/member/ci` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 125 | 指数专题 | - | `pro.ci_daily`（中信行业指数日行情） | `GET /api/v1/tushare/index/sector/ci` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 126 | 指数专题 | - | `pro.index_global`（国际主要指数） | `GET /api/v1/tushare/index/quote/global` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 127 | 指数专题 | - | `pro.idx_factor_pro`（指数技术面因子(专业版)） | `GET /api/v1/tushare/index/quote/factor` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 128 | 指数专题 | - | `pro.daily_info`（沪深市场每日交易统计） | `GET /api/v1/tushare/raw/daily_info` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 129 | 指数专题 | - | `pro.sz_daily_info`（深圳市场每日交易情况） | `GET /api/v1/tushare/raw/sz_daily_info` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 130 | 公募基金 | - | `pro.fund_basic`（基金列表） | `GET /api/v1/tushare/fund/basic` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 131 | 公募基金 | - | `pro.fund_company`（基金管理人） | `GET /api/v1/tushare/fund/company` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 132 | 公募基金 | - | `pro.fund_manager`（基金经理） | `GET /api/v1/tushare/fund/manager` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 133 | 公募基金 | - | `pro.mkt_idx_bmk`（基金业绩基准） | `GET /api/v1/tushare/raw/mkt_idx_bmk` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 134 | 公募基金 | - | `pro.fund_share`（基金规模） | `GET /api/v1/tushare/fund/share` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 135 | 公募基金 | - | `pro.fund_nav`（基金净值） | `GET /api/v1/tushare/fund/nav` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 136 | 公募基金 | - | `pro.fund_div`（基金分红） | `GET /api/v1/tushare/fund/div` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 137 | 公募基金 | - | `pro.fund_portfolio`（基金持仓） | `GET /api/v1/tushare/fund/portfolio` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 138 | 公募基金 | - | `pro.fund_factor_pro`（基金技术面因子(专业版)） | `GET /api/v1/tushare/fund/factor` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 139 | 期货数据 | - | `pro.fut_basic`（合约信息） | `GET /api/v1/tushare/fut/basic` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 140 | 期货数据 | - | `pro.fut_trade_cal`（期货交易日历） | `GET /api/v1/tushare/raw/fut_trade_cal` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 141 | 期货数据 | - | `pro.fut_daily`（日线行情） | `GET /api/v1/tushare/fut/daily` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 142 | 期货数据 | - | `pro.fut_weekly_monthly`（期货周/月线行情(每日更新)） | `GET /api/v1/tushare/fut/weekly-monthly` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 143 | 期货数据 | - | `pro.ft_mins`（历史分钟行情） | `GET /api/v1/tushare/raw/ft_mins` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 144 | 期货数据 | - | `pro.rt_fut_min`（实时分钟行情） | `GET /api/v1/tushare/raw/rt_fut_min` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 145 | 期货数据 | - | `pro.fut_wsr`（仓单日报） | `GET /api/v1/tushare/fut/wsr` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 146 | 期货数据 | - | `pro.fut_settle`（每日结算参数） | `GET /api/v1/tushare/fut/settle` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 147 | 期货数据 | - | `pro.fut_holding`（每日持仓排名） | `GET /api/v1/tushare/fut/holding` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 148 | 期货数据 | - | `pro.fut_index_daily`（南华期货指数日线行情） | `GET /api/v1/tushare/raw/fut_index_daily` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 149 | 期货数据 | - | `pro.fut_mapping`（期货主力与连续合约） | `GET /api/v1/tushare/fut/mapping` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 150 | 期货数据 | - | `pro.fut_weekly_detail`（期货主要品种交易周报） | `GET /api/v1/tushare/fut/weekly-detail` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 151 | 期货数据 | - | `pro.ft_limit`（期货合约涨跌停价格） | `GET /api/v1/tushare/fut/limit` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 152 | 现货数据 | - | `pro.sge_basic`（上海黄金基础信息） | `GET /api/v1/tushare/spot/gold/basic` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 153 | 现货数据 | - | `pro.sge_daily`（上海黄金现货日行情） | `GET /api/v1/tushare/spot/gold/daily` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 154 | 期权数据 | - | `pro.opt_basic`（期权合约信息） | `GET /api/v1/tushare/opt/basic` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 155 | 期权数据 | - | `pro.opt_daily`（期权日线行情） | `GET /api/v1/tushare/opt/daily` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 156 | 期权数据 | - | `pro.opt_mins`（期权分钟行情） | `GET /api/v1/tushare/opt/mins` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 157 | 债券专题 | - | `pro.cb_basic`（可转债基础信息） | `GET /api/v1/tushare/cb/basic` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 158 | 债券专题 | - | `pro.cb_issue`（可转债发行） | `GET /api/v1/tushare/cb/issue` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 159 | 债券专题 | - | `pro.cb_call`（可转债赎回信息） | `GET /api/v1/tushare/cb/call` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 160 | 债券专题 | - | `pro.cb_rate`（可转债票面利率） | `GET /api/v1/tushare/cb/rate` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 161 | 债券专题 | - | `pro.cb_daily`（可转债行情） | `GET /api/v1/tushare/cb/daily` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 162 | 债券专题 | - | `pro.top10_cb_holders`（可转债十大持有人） | `GET /api/v1/tushare/raw/top10_cb_holders` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 163 | 债券专题 | - | `pro.cb_factor_pro`（可转债技术面因子(专业版)） | `GET /api/v1/tushare/cb/factor` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 164 | 债券专题 | - | `pro.cb_price_chg`（可转债转股价变动） | `GET /api/v1/tushare/cb/price-chg` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 165 | 债券专题 | - | `pro.cb_share`（可转债转股结果） | `GET /api/v1/tushare/cb/share` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 166 | 债券专题 | - | `pro.cb_rating`（可转债债券评级） | `GET /api/v1/tushare/raw/cb_rating` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 167 | 债券专题 | - | `pro.repo_daily`（债券回购日行情） | `GET /api/v1/tushare/bond/repo` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 168 | 债券专题 | - | `pro.bc_otcqt`（柜台流通式债券报价） | `GET /api/v1/tushare/bond/otc-quote` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 169 | 债券专题 | - | `pro.bc_bestotcqt`（柜台流通式债券最优报价） | `GET /api/v1/tushare/bond/otc-best-quote` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 170 | 债券专题 | - | `pro.bond_blk`（大宗交易） | `GET /api/v1/tushare/raw/bond_blk` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 171 | 债券专题 | - | `pro.bond_blk_detail`（大宗交易明细） | `GET /api/v1/tushare/raw/bond_blk_detail` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 172 | 债券专题 | - | `pro.yc_cb`（国债收益率曲线） | `GET /api/v1/tushare/rate/yc-cb` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 173 | 债券专题 | - | `pro.eco_cal`（全球财经事件） | `GET /api/v1/tushare/raw/eco_cal` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 174 | 外汇数据 | - | `pro.fx_obasic`（外汇基础信息（海外）） | `GET /api/v1/tushare/fx/basic` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 175 | 外汇数据 | - | `pro.fx_daily`（外汇日线行情） | `GET /api/v1/tushare/fx/daily` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 176 | 港股数据 | - | `pro.hk_basic`（港股基础信息） | `GET /api/v1/tushare/hk/basic` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 177 | 港股数据 | - | `pro.hk_tradecal`（港股交易日历） | `GET /api/v1/tushare/hk/trade-cal` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 178 | 港股数据 | - | `pro.hk_daily`（港股日线行情） | `GET /api/v1/tushare/hk/quote/daily` | - | - | 单独权限；环境实测约1次/小时；MR兜底 | 已审查 |
| 179 | 港股数据 | - | `pro.hk_daily_adj`（港股复权行情） | `GET /api/v1/tushare/hk/quote/daily-adj` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 180 | 港股数据 | - | `pro.hk_adjfactor`（港股复权因子） | `GET /api/v1/tushare/hk/quote/adj-factor` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 181 | 港股数据 | - | `pro.hk_mins`（港股分钟行情） | `GET /api/v1/tushare/hk/quote/mins` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 182 | 港股数据 | - | `pro.rt_hk_k`（港股实时日线） | `GET /api/v1/tushare/hk/quote/realtime` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 183 | 港股数据 | - | `pro.hk_income`（港股利润表） | `GET /api/v1/tushare/hk/fina/income` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 184 | 港股数据 | - | `pro.hk_balancesheet`（港股资产负债表） | `GET /api/v1/tushare/hk/fina/balancesheet` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 185 | 港股数据 | - | `pro.hk_cashflow`（港股现金流量表） | `GET /api/v1/tushare/hk/fina/cashflow` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 186 | 港股数据 | - | `pro.hk_fina_indicator`（港股财务指标数据） | `GET /api/v1/tushare/hk/fina/indicator` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 187 | 美股数据 | - | `pro.us_basic`（美股基础信息） | `GET /api/v1/tushare/us/basic` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 188 | 美股数据 | - | `pro.us_tradecal`（美股交易日历） | `GET /api/v1/tushare/us/trade-cal` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 189 | 美股数据 | - | `pro.us_daily`（美股日线行情） | `GET /api/v1/tushare/us/quote/daily` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 190 | 美股数据 | - | `pro.us_daily_adj`（美股复权行情） | `GET /api/v1/tushare/us/quote/daily-adj` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 191 | 美股数据 | - | `pro.us_adjfactor`（美股复权因子） | `GET /api/v1/tushare/us/quote/adj-factor` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 192 | 美股数据 | - | `pro.us_income`（美股利润表） | `GET /api/v1/tushare/us/fina/income` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 193 | 美股数据 | - | `pro.us_balancesheet`（美股资产负债表） | `GET /api/v1/tushare/us/fina/balancesheet` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 194 | 美股数据 | - | `pro.us_cashflow`（美股现金流量表） | `GET /api/v1/tushare/us/fina/cashflow` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 195 | 美股数据 | - | `pro.us_fina_indicator`（美股财务指标数据） | `GET /api/v1/tushare/us/fina/indicator` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 196 | 宏观经济 / 国内宏观 | - | `pro.cn_schedule`（中国经济数据发布日程） | `GET /api/v1/tushare/raw/cn_schedule` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 197 | 宏观经济 / 国内宏观 / 利率数据 | - | `pro.shibor`（Shibor利率） | `GET /api/v1/tushare/rate/shibor` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 198 | 宏观经济 / 国内宏观 / 利率数据 | - | `pro.shibor_quote`（Shibor报价数据） | `GET /api/v1/tushare/rate/shibor-quote` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 199 | 宏观经济 / 国内宏观 / 利率数据 | - | `pro.shibor_lpr`（LPR贷款基础利率） | `GET /api/v1/tushare/rate/lpr` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 200 | 宏观经济 / 国内宏观 / 利率数据 | - | `pro.libor`（Libor利率） | `GET /api/v1/tushare/rate/libor` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 201 | 宏观经济 / 国内宏观 / 利率数据 | - | `pro.hibor`（Hibor利率） | `GET /api/v1/tushare/rate/hibor` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 202 | 宏观经济 / 国内宏观 / 利率数据 | - | `pro.wz_index`（温州民间借贷利率） | `GET /api/v1/tushare/rate/wenzhou` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 203 | 宏观经济 / 国内宏观 / 利率数据 | - | `pro.gz_index`（广州民间借贷利率） | `GET /api/v1/tushare/rate/guangzhou` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 204 | 宏观经济 / 国内宏观 / 国民经济 | - | `pro.cn_gdp`（国内生产总值（GDP）） | `GET /api/v1/tushare/macro/gdp` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 205 | 宏观经济 / 国内宏观 / 价格指数 | - | `pro.cn_cpi`（居民消费价格指数（CPI）） | `GET /api/v1/tushare/raw/cn_cpi` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 206 | 宏观经济 / 国内宏观 / 价格指数 | - | `pro.cn_ppi`（工业生产者出厂价格指数（PPI）） | `GET /api/v1/tushare/raw/cn_ppi` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 207 | 宏观经济 / 国内宏观 / 金融 / 货币供应量 | - | `pro.cn_m`（货币供应量（月）） | `GET /api/v1/tushare/macro/m` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 208 | 宏观经济 / 国内宏观 / 金融 / 社会融资 | - | `pro.sf_month`（社融增量（月度）） | `GET /api/v1/tushare/macro/sf` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 209 | 宏观经济 / 国内宏观 / 景气度 | - | `pro.cn_pmi`（采购经理指数（PMI）） | `GET /api/v1/tushare/macro/pmi` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 210 | 宏观经济 / 国际宏观 / 美国利率 | - | `pro.us_tycr`（国债收益率曲线利率） | `GET /api/v1/tushare/rate/us-tycr` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 211 | 宏观经济 / 国际宏观 / 美国利率 | - | `pro.us_trycr`（国债实际收益率曲线利率） | `GET /api/v1/tushare/rate/us-trycr` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 212 | 宏观经济 / 国际宏观 / 美国利率 | - | `pro.us_tbr`（短期国债利率） | `GET /api/v1/tushare/rate/us-tbr` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 213 | 宏观经济 / 国际宏观 / 美国利率 | - | `pro.us_tltr`（国债长期利率） | `GET /api/v1/tushare/rate/us-tltr` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 214 | 宏观经济 / 国际宏观 / 美国利率 | - | `pro.us_trltr`（国债长期利率平均值） | `GET /api/v1/tushare/rate/us-trltr` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 215 | 大模型语料 | - | `pro.npr`（国家政策库） | `GET /api/v1/tushare/raw/npr` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 216 | 大模型语料 | - | `pro.research_report`（券商研究报告） | `GET /api/v1/tushare/raw/research_report` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 217 | 大模型语料 | - | `pro.monetary_policy`（央行货币政策执行报告） | `GET /api/v1/tushare/raw/monetary_policy` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 218 | 大模型语料 | - | `pro.news`（新闻快讯（短讯）） | `GET /api/v1/tushare/raw/news` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 219 | 大模型语料 | - | `pro.major_news`（新闻通讯（长篇）） | `GET /api/v1/tushare/raw/major_news` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 220 | 大模型语料 | - | `pro.cctv_news`（新闻联播文字稿） | `GET /api/v1/tushare/raw/cctv_news` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 221 | 大模型语料 | - | `pro.anns_d`（上市公司公告） | `GET /api/v1/tushare/stock/anns` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 222 | 大模型语料 | - | `pro.irm_qa_sh`（上证e互动问答） | `GET /api/v1/tushare/raw/irm_qa_sh` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 223 | 大模型语料 | - | `pro.irm_qa_sz`（深证易互动问答） | `GET /api/v1/tushare/raw/irm_qa_sz` | - | - | 单独权限/高积分；失败503 | 已审查 |
| 224 | 量化因子库 | - | `pro.factor_list`（因子列表） | `GET /api/v1/tushare/factor/list`<br>`GET /api/v1/tushare/raw/factor_list` | - | - | 专用端点含7日目录缓存；单独权限/高积分；失败503 | 已审查 |
| 225 | 量化因子库 | - | `pro.factor_value`（因子数据） | `GET /api/v1/tushare/factor/value`<br>`GET /api/v1/tushare/raw/factor_value` | - | - | 专用端点含缓存/分页/退避/交易日回退/可选市场分位；单独权限/高积分；失败503 | 已审查 |
| 226 | 自选组合 | - | `pro.p_list`（组合列表） | `GET /api/v1/tushare/raw/p_list` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 227 | 自选组合 | - | `pro.p_get`（成分查询） | `GET /api/v1/tushare/raw/p_get` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 228 | 自选组合 | - | `pro.p_save`（组合保存） | `POST /api/v1/tushare/raw/p_save` | - | - | 可用；有副作用，仅POST | 已审查 |
| 229 | 自选组合 | - | `pro.p_delete`（组合删除） | `POST /api/v1/tushare/raw/p_delete` | - | - | 可用；有副作用，仅POST | 已审查 |
| 230 | 股票数据 / 行情数据 | - | `pro.rt_min`（A股实时分钟） | `GET /api/v1/tushare/raw/rt_min` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 231 | 股票数据 / 行情数据 | - | `pro.rt_min_daily`（A股实时分钟-日累计） | `GET /api/v1/tushare/raw/rt_min_daily` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 232 | ETF专题 | - | `pro.rt_etf_k`（ETF实时日线） | `GET /api/v1/tushare/etf/realtime` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 233 | 股票数据 / 行情数据 | - | `pro.rt_k`（A股实时日线） | `GET /api/v1/tushare/raw/rt_k` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 234 | ETF专题 | - | `pro.rt_etf_min`（ETF实时分钟） | `GET /api/v1/tushare/raw/rt_etf_min` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 235 | ETF专题 | - | `pro.rt_etf_min_daily`（ETF实时分钟-日累计） | `GET /api/v1/tushare/raw/rt_etf_min_daily` | - | - | 分钟/实时单独权限；失败503 | 已审查 |
| 236 | 现有补充 / 资金通道 | - | `pro.ccass_hold`（中央结算系统持股统计） | `GET /api/v1/tushare/flow/ccass/stat` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 237 | 现有补充 / 资金通道 | - | `pro.ccass_hold_detail`（中央结算系统持股明细） | `GET /api/v1/tushare/flow/ccass/detail` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 238 | 现有补充 / 公募基金 | - | `pro.fund_sales_ratio`（基金销售保有规模占比） | `GET /api/v1/tushare/fund/sales-ratio` | - | - | 上游未开放/无权限；结构化503 | 已审查 |
| 239 | 现有补充 / 公募基金 | - | `pro.fund_sales_vol`（基金销售机构保有规模） | `GET /api/v1/tushare/fund/sales-vol` | - | - | 上游未开放/无权限；结构化503 | 已审查 |
| 240 | 现有补充 / 港股通 | - | `pro.ggt_daily`（港股通每日成交统计） | `GET /api/v1/tushare/hk/ggt/daily` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 241 | 现有补充 / 港股通 | - | `pro.ggt_monthly`（港股通每月成交统计） | `GET /api/v1/tushare/hk/ggt/monthly` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 242 | 现有补充 / 港股通 | - | `pro.ggt_top10`（港股通十大成交股） | `GET /api/v1/tushare/hk/ggt/top10` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
| 243 | 现有补充 / 资金通道 | - | `pro.hk_hold`（沪深港通持股明细） | `GET /api/v1/tushare/flow/hsgt/hold` | - | - | 可用（受Token积分/上游频限约束） | 已审查 |
