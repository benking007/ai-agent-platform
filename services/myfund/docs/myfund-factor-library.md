# myfund 因子库（统一清单）

- 版本：v0.2（2026-09-07，由 tushare-factor-commands.md + local-factor-tags.md 合并）
- 状态：清单稿；接入/调用/清洗/管理页设计见 `docs/factor-system.md`
- 数据策略（用户 2026-09-07）：Tushare 因子库已购；**因子库优先、本地为辅**；
  `#因子` 默认走 Tushare，失败/缺值降级本地（带降级标记）
- **统一视角：无论来源是 Tushare 还是 fin-data/本地，都是 myfund 因子库的成员**；
  来源（source）只是每个因子的属性，不是割裂的库。

---

## 1. 首批可调用因子（统一清单，按投资用途分组）

> 字段说明：来源=tushare（factor_key 为 Tushare 因子原名，factor_value 取数）/ local_direct（本地端点直供）/
> local_calc（本地 kline 自算）；档位=P0（首批核心 12，先跑通链路）/ P1（补齐维度）；
> 双源条目：tushare 主 + local 备（口径对账见 factor-system.md §4.6）。

### A. 价值类 —— "贵不贵"

| #因子 | factor_key | 来源 | 含义与解读口径 | 档位 |
|---|---|---|---|---|
| `#EP因子` | earnings_to_price | tushare / local(1/PE) | 盈利收益率=归母净利TTM/市值（PE 倒数），越高越便宜 | P0 |
| `#BP因子` | book_to_market | tushare / local(1/PB) | 账面市值比，越高越便宜（价值风格） | P1 |
| `#SP因子` | sales_to_market | tushare / local(1/PS) | 市销率倒数，盈利波动大/亏损企业适用 | P1 |
| `#股息率因子` | dividend_yield_3y_avg | tushare / local(dv_ttm) | 近 3 年实派分红均值/股价；本地为 TTM 口径 | P1 |
| `#PEG5Y因子` | pegh5 | tushare | 5 年 EPS 复合增速口径 PEG（官方取负+截面排名） | P0 |
| `#FCF市值比` | fcf_to_market | tushare / local(三表自算) | 自由现金流/市值 | P1 |

### B. 成长类 —— "在不在增长"

| #因子 | factor_key | 来源 | 含义与解读口径 | 档位 |
|---|---|---|---|---|
| `#PEG因子` | peg_252d | tushare / local(PE÷yoy) | PEG=PE/(EPS 增速×100)，252 交易日口径 | P0 |
| `#净利增速` | yoy_net_profit | tushare / local(fina_indicator yoynetprofit) | 净利润同比 | P0 |
| `#营收增速` | yoy_revenue | tushare / local(yoy_tr) | 营收同比 | P1 |
| `#ROE增速` | yoy_roe | tushare / local(roe_yoy) | ROE 同比变化 | P1 |

### C. 质量类 —— "赚得实不实"

| #因子 | factor_key | 来源 | 含义与解读口径 | 档位 |
|---|---|---|---|---|
| `#ROE因子` | roe_ttm | tushare / local(fina_indicator) | ROE(TTM)=归母净利/净资产（双源） | P1 |
| `#毛利率因子` | gpm_ttm | tushare / local(fina_indicator) | 毛利率 TTM（双源） | P1 |
| `#净利率因子` | npm_ttm | tushare / local(fina_indicator) | 净利率 TTM（双源） | P1 |
| `#ROE改善` | delta_roe | local(自算环比) / tushare | ROE 环比变化，基本面拐点信号 | P1 |

### D. 动量·反转类 —— "趋势与拐点"

| #因子 | factor_key | 来源 | 含义与解读口径 | 档位 |
|---|---|---|---|---|
| `#20日动量` | return_21d | tushare / local(kline 自算) | 近 21 交易日累计收益 | P1 |
| `#60日动量` | return_63d | tushare / local(kline 自算) | 近 63 交易日累计收益 | P0 |
| `#年动量` | return_252d | tushare / local(kline 自算) | 近 252 交易日累计收益（经典截面动量） | P0 |
| `#RSRS` | rsrs | tushare / local(自算) | 高低价 OLS 斜率（18/200 窗口）趋势强度 | P0 |
| `#RSI` | rsi | tushare / local(stk_factor) | 相对强弱，超买超卖 | P0 |
| `#小盘反转` | small_cap_reversal_21d | tushare | 小市值+21 日反转（截面排名） | P1 |

### E. 波动·风险类 —— "风险多大"

| #因子 | factor_key | 来源 | 含义与解读口径 | 档位 |
|---|---|---|---|---|
| `#波动率` | return_std_21d(可切252d) | tushare / local(kline 自算) | 21 日收益标准差 | P0 |
| `#Beta` | beta_250d_000300 | tushare / local(自算) | 相对沪深300 的 250d Beta | P0 |
| `#振幅` | high_low_21d | tushare / local(自算) | 21 日净值最高/最低比 | P1 |
| `#夏普` | sharpe_60d(可切750d) | tushare / local(自算) | 60 日收益均值/标准差 | P0 |

### F. 流动性·规模类 —— "好不好交易"

| #因子 | factor_key | 来源 | 含义与解读口径 | 档位 |
|---|---|---|---|---|
| `#换手率` | avg_turnover_21d | tushare / local(daily_basic turnover_rate) | 平均换手率 | P0 |
| `#换手偏离` | bias_turn_21d_252d | tushare / local(自算) | 21d 换手相对 252d 均值偏离（放量/缩量） | P1 |
| `#市值因子` | size / float_size | tushare / local(total_mv) | 总市值/流通市值 | P1 |
| `#成交额均量` | amount_ma_20d | local(kline 自算) / tushare | 20 日成交额均量（承接力） | P1 |

### G. 资金·筹码·股东类（本地直供，Tushare 因子库无对应——增量面）

| #因子 | 数据源（local_direct） | 含义 | 档位 |
|---|---|---|---|
| `#主力净流入` | moneyflow | 当日/5日/10日主力净流入额与占比 | P1 |
| `#龙虎榜` | top_list / top_inst | 净买额、机构席位占比 | P1 |
| `#融资余额` | margin | 融资余额/净买入（两融情绪） | P1 |
| `#获利比例` | cyq_perf | 筹码获利比例（winner_rate） | P1 |
| `#筹码成本` | cyq_chips | 平均成本/90% 成本区间 | P1 |
| `#股东户数` | stk_holdernumber | 户数及环比 | P1 |
| `#股东增减持` | stk_holdertrade | 增减持净额 | P1 |
| `#质押比例` | pledge_stat | 股权质押比例 | P1 |
| `#解禁占比` | share_float | 限售解禁占比 | P1 |
| `#一致预期` | report_rc | 券商一致预期净利/机构数 | P1 |

### H. 资产与宏观类（标的外状态因子，本地直供）

| #因子 | 数据源 | 含义 | 档位 |
|---|---|---|---|
| `#基金区间收益` | fund_nav_return / fund_nav_cache | 基金 3/6/12 月收益 | P1 |
| `#黄金收盘` | gold_close_cache / sge_daily | 黄金现货收盘与涨跌 | P1 |
| `#CPI/PPI` | cn_cpi / cn_ppi | 通胀状态 | P1 |
| `#PMI` | cn_pmi | 景气度 | P1 |
| `#社融/M2` | sf_month / cn_m | 流动性 | P1 |
| `#利率状态` | shibor_lpr / shibor / us_tycr | LPR/Shibor/美债 | P1 |

---

## 2. 关键口径速览（P0 与常用者）

| factor_key | 口径要点 |
|---|---|
| pegh5 | PEGH5=Close/(EPS_Growth_5Y×EPS_TTM)；官方取负值+横截面排名，PEG 越低得分越高 |
| peg_252d | PEG=PE/(EPS 增速×100)，PE=Close/EPS_TTM，增速为 252 交易日 EPS 变化 |
| earnings_to_price | 归母净利TTM/市值 = EPS_TTM/收盘价 |
| rsrs | OLS(high~low) 18d 斜率，200d 标准化 |
| beta_250d_000300 | 个股与沪深300 的 250d Cov/Var |
| sharpe_60d | 60d 收益均值/标准差（无风险=0 简化口径） |
| return_252d | 252 交易日累计收益 Π(1+r)-1（须前复权序列） |
| high_low_21d | 21d 净值曲线最高/最低比 |
| 本地 PEG（近似） | PE÷净利同比（yoy），与 peg_252d 口径不同，输出必须标注 |

---

## 3. 双源与降级规则

1. 同一投资含义 Tushare 与本地都有（EP/BP/ROE/毛利率/动量/波动/Beta/换手…）：
   `#因子` 默认 Tushare（因子库优先）；Tushare 失败/缺值/超限 → 自动降级本地并带降级标记；
2. 仅本地有（资金流/两融/筹码/股东/宏观/基金黄金）→ 直接本地；
3. 仅 Tushare 有（pegh5/etp5/Alpha101 等合成类）→ 只能 Tushare；
4. 季度抽样对账（20 样本股，tushare vs local 同因子，偏差>1% 记告警），持续偏差停用 local 实现
   （细节见 factor-system.md §4.6）；
5. 每因子输出自带 source 与 as_of；口径不同的同名/近似因子禁止混比。

---

## 4. 接入状态与档位

- **P0（首批核心 12，先跑通链路）**：EP/PEG5Y/PEG/净利增速/60日动量/年动量/RSRS/RSI/波动率/Beta/夏普/换手率
  ——覆盖"贵不贵/增不增/趋势拐点/风险"四个最常见投顾问题；
- **P1（补齐维度）**：本清单其余条目（价值其余/质量/成长其余/动量其余/流动其余 + G/H 增量面）；
- P2 备选（按需）：Alpha101 精选、换手偏离族（bias_turn_*/bias_std_turn_*）、Growth 其余同比族、
  Quality 变化族（delta_*）——完整 202 因子速览见附录。

---

## 5. 覆盖结论（本地 vs Tushare，决策依据）

- Tushare 首批 26 个中，本地可替代/直供约 24 个（价值 6 全可算、质量 4 直供、成长 4 直供、
  动量波动可自算）；真正依赖因子库付费的只有**横截面合成类**（pegh5/etp5/小盘反转截面版）与 Alpha101；
- 但已购因子库，**策略上仍以 Tushare 为准**（统一口径、免自算工程、权威性），本地仅作兜底与增量；
- 本地独有增量（资金/两融/筹码/股东/一致预期/宏观/基金黄金）是分析场景高价值补充。

---

## 附录：Tushare 因子库全量速览（202 因子 / 9 类，P2 扩展参考）

- Alpha101(31)：alpha101_1…alpha101_101（世坤公式子集，黑箱不入首批）
- Growth(15)：peg_252d、np_ttm_qoq、yoy_net_profit、yoy_ocf、gross_margin_qoq、yoy_roa、
  yoy_net_asset、yoy_revenue、yoy_roe、yoy_total_asset、eaa、eap、asset_growth_qoq
- Liquidity(35)：avg_turnover_{5,10,20,21,42,63,126,252}d、std_turnover_*、bias_turn_*/bias_std_turn_*、
  amount_ma_20d、turnover_ma_20d、volume_alpha_300d_{000001,000300}、sum_abs_rtn_amount_20d 等
- Momentum(20)：return_{5,21,42,63,126,252}d、ma_20d、alpha_{125,250,500,1000}d_000300、
  alpha_{528,792,1320}d_000001、rsrs、MACD、dif、dea、days_down_up、price_position_ir_60d
- Quality(59)：roe_ttm、roe_y/roa_y/roa_ttm、gpm/npm/opm 系列(ttm/y/q/qoq)、eps_ttm、
  debt_asset_ratio、current/quick/cash_ratio、delta_* 变化族、inventory/receivable/fixed_asset_turnover、
  quality_composite、financial_leverage 等
- Reversal(3)：small_cap_reversal_21d、rsi、price_dist
- Risk(25)：return_std_{21,42,63,126,252}d、high_low_*、beta_{60,125,250,500,1000,1320}d_000300、
  sharpe_{60,750}d、adjusted_sharpe_750d、volume_beta_120d、sigma_1320d、log_price、
  days_beyond_upper_lower_21d、beta_consistency_1320d
- Size(3)：size、float_size、nl_size
- Value(11)：earnings_to_price、book_to_market、sales_to_market、ocf_to_market、fcf_to_market、
  ebitda_to_market、ncf_to_market、earnings_cut_to_market、etp5、pegh5、dividend_yield_3y_avg

官方文档：因子列表 https://tushare.pro/document/2?doc_id=486 ｜ 因子值 https://tushare.pro/document/2?doc_id=490
