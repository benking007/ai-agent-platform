# Tushare Skills Coverage（一期 + 二期 + 三期）

本文是 fin-data 通过 Tushare HTTP 透传的 **38 个 skill / 151 个端点 / 300 个测试** 的完整映射索引。

**底层共用**：`tushare_client_pool`（缓存 + 限速 + 错误归一）+ `tushare_routes_util`（DataFrame→JSON / NaN→None / kwargs 清理 / 错误响应）。所有路由统一返回 `{count, items}`，错误统一 503 + `{error: ...}`。

---

## 一、总览

| 阶段 | 范围 | skill 数 | 端点 | 测试 | 路由文件 |
|---|---|---:|---:|---:|---|
| **P1 基础设施** | tushare_client_pool / util | — | — | 13 | `tushare_client_pool.py` / `tushare_routes_util.py` |
| **P2 ETF** | basic + quote | 2 | 7 | 15 | `tushare_etf_routes.py` |
| **P3 公募基金** | basic / nav / portfolio / sales | 4 | 10 | 16 | `tushare_fund_routes.py` |
| **P4 现货+外汇** | spot-gold / fx | 2 | 4 | 8 | `tushare_spot_fx_routes.py` |
| **B1 A股·基础+行情** | stock-basic / -company / -quote | 3 | 13 | 21 | `tushare_stock_routes.py` |
| **B1.5 A股·行情辅助** | daily-basic / limit / auction-cyq / factor | 4 | 15 | 21 | `tushare_stock_aux_routes.py` |
| **B2 A股·财务（含 pledge）** | fina-statement / -indicator / -event | 3 | 13 | 27 | `tushare_fina_routes.py` |
| **B3 A股·资金/通道** | flow-trade / -margin / -hsgt | 3 | 13 | 21 | `tushare_flow_routes.py` |
| **B4 港股 + 港股通** | hk-basic / -quote / -fina / -ggt | 4 | 14 | 28 | `tushare_hk_routes.py` |
| **B5 美股** | us-quote / -fina | 2 | 9 | 23 | `tushare_us_routes.py` |
| **C1 指数** | index-basic / -quote / -component / -sector | 4 | 15 | 23 | `tushare_index_routes.py` |
| **C2 期货 + 期权** | fut / opt | 2 | 12 | 25 | `tushare_futopt_routes.py` |
| **C3a 利率 + 国债** | rate-money / rate-bond | 2 | 13 | 24 | `tushare_rate_routes.py` |
| **C3b 可转债 + 回购 + 柜台** | cb / bond-otc | 2 | 11 | 20 | `tushare_cbbond_routes.py` |
| **C4 宏观** | macro | 1 | 4 | 15 | `tushare_macro_routes.py` |
| **合计** | — | **38** | **151** | **300** | — |

---

## 二、按 skill 分组的端点清单

### 一期（P2-P4）：场内基金 + 公募 + 现货/外汇（21 端点）

#### `fin-data-etf-basic`（4）— `/api/v1/tushare/etf/...`
- `/etf/basic` → etf_basic
- `/etf/index` → etf_index
- `/etf/share-size` → etf_share_size
- `/etf/adj` → fund_adj

#### `fin-data-etf-quote`（3）
- `/etf/daily` → fund_daily
- `/etf/min` → stk_mins
- `/etf/realtime` → rt_etf_k

#### `fin-data-fund-basic`（4）— `/api/v1/tushare/fund/...`
- `/fund/basic` → fund_basic
- `/fund/company` → fund_company
- `/fund/manager` → fund_manager
- `/fund/share` → fund_share

#### `fin-data-fund-nav`（2）
- `/fund/nav` → fund_nav
- `/fund/div` → fund_div

#### `fin-data-fund-portfolio`（2）
- `/fund/portfolio` → fund_portfolio
- `/fund/factor` → fund_factor_pro

#### `fin-data-fund-sales`（2）
- `/fund/sales-ratio` → fund_sales_ratio
- `/fund/sales-vol` → fund_sales_vol

#### `fin-data-spot-gold`（2）— `/api/v1/tushare/spot/...`
- `/spot/gold/basic` → sge_basic
- `/spot/gold/daily` → sge_daily

#### `fin-data-fx`（2）— `/api/v1/tushare/fx/...`
- `/fx/basic` → fx_obasic
- `/fx/daily` → fx_daily

---

### B1 A 股·基础+行情（13）— `/api/v1/tushare/stock/...`

#### `fin-data-stock-basic`（4）
- `/stock/basic` → stock_basic
- `/stock/namechange` → namechange
- `/stock/st-list` → stock_st
- `/stock/trade-cal` → trade_cal

#### `fin-data-stock-company`（3）
- `/stock/company` → stock_company
- `/stock/managers` → stk_managers
- `/stock/anns` → **anns_d**（注意非 anns）

#### `fin-data-stock-quote`(6)
- `/stock/quote/daily` → daily
- `/stock/quote/weekly` / `/monthly` → stk_weekly_monthly（共享 freq=week/month）
- `/stock/quote/weekly-adj` / `/monthly-adj` → stk_week_month_adj（共享 freq）
- `/stock/quote/adj-factor` → adj_factor

---

### B1.5 A 股·行情辅助（15）

#### `fin-data-stock-daily-basic`（4）
- `/stock/daily-basic` → daily_basic
- `/stock/index-daily-basic` → index_dailybasic
- `/stock/premarket` → stk_premarket
- `/stock/suspend` → suspend_d

#### `fin-data-stock-limit`（5）— **api 名易混**
- `/stock/limit/price` → stk_limit
- `/stock/limit/list` → **limit_list_d**（涨跌停/炸板）
- `/stock/limit/step` → **limit_step**（连板天梯）
- `/stock/limit/cpt` → **limit_cpt_list**（最强板块）
- `/stock/limit/ths` → **limit_list_ths**（同花顺）

#### `fin-data-stock-auction-cyq`（4）
- `/stock/auction/open` → stk_auction_o
- `/stock/auction/close` → stk_auction_c
- `/stock/cyq/chips` → **cyq_chips**（分布，ts_code 必填）
- `/stock/cyq/perf` → **cyq_perf**（胜率，ts_code 必填）

#### `fin-data-stock-factor`（2）
- `/stock/quote/factor` → stk_factor（含三套复权 OHLC，可代 pro_bar）
- `/stock/quote/factor-pro` → stk_factor_pro

---

### B2 A 股·财务（13，含 pledge）— `/api/v1/tushare/fina/...`

#### `fin-data-fina-statement`（4）
- `/fina/income` → income / `/balancesheet` → balancesheet / `/cashflow` → cashflow / `/audit` → fina_audit

（4 端点 ts_code 全部必填；report_type 数字编码；comp_type 1工商业/2银行/3保险/4证券）

#### `fin-data-fina-indicator`（4）
- `/fina/indicator` → fina_indicator
- `/fina/mainbz` → fina_mainbz（type=P/D/I）
- `/fina/express` → express
- `/fina/forecast` → forecast（ts_code/ann_date 二选一，type=预增/...）

#### `fin-data-fina-event`（5）
- `/fina/dividend` → dividend
- `/fina/share-float` → share_float
- `/fina/repurchase` → repurchase（允许空查询）
- `/fina/pledge-detail` → pledge_detail（ts_code 必填）
- `/fina/pledge-stat` → pledge_stat

---

### B3 A 股·资金/通道（13）— `/api/v1/tushare/flow/...`

#### `fin-data-flow-trade`（4）
- `/flow/block-trade` → block_trade（A 股大宗，**非 bond_blk**）
- `/flow/top-list` → top_list（trade_date 必填）
- `/flow/top-inst` → top_inst（trade_date 必填）
- `/flow/hm-detail` → hm_detail

#### `fin-data-flow-margin`（4）
- `/flow/margin` → margin（按交易所）
- `/flow/margin-detail` → margin_detail（按个股）
- `/flow/margin-secs` → margin_secs（标的列表）
- `/flow/slb` → slb_len（转融资）

#### `fin-data-flow-hsgt`（5）
- `/flow/hsgt/list` → stock_hsgt（type 必填）
- `/flow/hsgt/top10` → hsgt_top10（沪深股通北向）
- `/flow/hsgt/hold` → hk_hold（exchange=SH/SZ 北向 / HK 南向）
- `/flow/ccass/detail` → ccass_hold_detail
- `/flow/ccass/stat` → **ccass_hold**（注意非 ccass_hold_stat）

---

### B4 港股 + 港股通（14）— `/api/v1/tushare/hk/...`

#### `fin-data-hk-basic`（2）
- `/hk/basic` → hk_basic / `/hk/trade-cal` → hk_tradecal

#### `fin-data-hk-quote`（5）
- `/hk/quote/daily` → hk_daily
- `/hk/quote/daily-adj` → hk_daily_adj
- `/hk/quote/adj-factor` → **hk_adjfactor**
- `/hk/quote/mins` → hk_mins（datetime 格式 `2026-04-30 09:30:00`）
- `/hk/quote/realtime` → rt_hk_k

#### `fin-data-hk-fina`（4）— **长表**（ind_name + **ind_value**）
- `/hk/fina/indicator` → hk_fina_indicator（report_type=Q1/Q2/Q3/Q4）
- `/hk/fina/income` → hk_income / `/balancesheet` → hk_balancesheet / `/cashflow` → hk_cashflow

#### `fin-data-hk-ggt`（3）— 港股通南向
- `/hk/ggt/top10` → ggt_top10（market_type=2 沪/4 深）
- `/hk/ggt/daily` → ggt_daily
- `/hk/ggt/monthly` → ggt_monthly（**用 month/start_month/end_month 而非 trade_date**）

---

### B5 美股（9）— `/api/v1/tushare/us/...`

#### `fin-data-us-quote`（5）
- `/us/basic` → us_basic
- `/us/trade-cal` → us_tradecal
- `/us/quote/daily` → us_daily
- `/us/quote/daily-adj` → us_daily_adj（入参 exchange=NAS/NYS/OTC；输出列 exchange，样例短码另见 us_adjfactor 的 ARC）
- `/us/quote/adj-factor` → **us_adjfactor**

#### `fin-data-us-fina`（4）— **长表**（ind_name + ind_value + ind_type）
- `/us/fina/indicator` → us_fina_indicator
- `/us/fina/income` → us_income（ind_name 中文如"营业收入"）
- `/us/fina/balancesheet` → us_balancesheet
- `/us/fina/cashflow` → us_cashflow

---

### C1 指数（15）— `/api/v1/tushare/index/...`

#### `fin-data-index-basic`（2）
- `/index/basic` → index_basic
- `/index/classify` → index_classify（申万 SW2014/SW2021）

#### `fin-data-index-quote`（6）
- `/index/quote/daily` → index_daily
- `/index/quote/weekly` → index_weekly
- `/index/quote/monthly` → index_monthly
- `/index/quote/realtime` → rt_idx_k（ts_code 必填）
- `/index/quote/factor` → idx_factor_pro
- `/index/quote/global` → index_global（标普 / 道指 / 富时中国 / 恒指）

#### `fin-data-index-component`（3）
- `/index/weight` → index_weight（沪深300 / 中证500 等成分权重）
- `/index/member/sw` → **index_member_all**（申万行业成分，**注意非 sw_member**）
- `/index/member/ci` → ci_index_member（中信行业成分）

#### `fin-data-index-sector`（4）
- `/index/sector/sw` → sw_daily
- `/index/sector/ci` → ci_daily
- `/index/sector/dc` → dc_daily（含 idx_type=概念板块/行业板块/地域板块）
- `/index/sector/ths` → ths_daily

---

### C2 期货 + 期权（12）— `/api/v1/tushare/fut/* + /opt/*`

#### `fin-data-fut`（9）
- `/fut/basic` → fut_basic（**exchange 必填**）
- `/fut/daily` → fut_daily
- `/fut/weekly-monthly` → fut_weekly_monthly（freq 必填）
- `/fut/limit` → **ft_limit**（**注意非 fut_limit**）
- `/fut/mapping` → fut_mapping（主力 / 连续合约映射）
- `/fut/wsr` → fut_wsr（仓单日报）
- `/fut/holding` → fut_holding（trade_date / symbol 至少一个）
- `/fut/settle` → fut_settle（trade_date / ts_code 至少一个）
- `/fut/weekly-detail` → fut_weekly_detail（**用 week/start_week/end_week** YYYYWW 周编号）

#### `fin-data-opt`（3）
- `/opt/basic` → opt_basic
- `/opt/daily` → opt_daily（ts_code/trade_date 至少一个）
- `/opt/mins` → opt_mins（ts_code+freq 必填，datetime 格式带空格冒号）

> 南华期货指数走 `index_daily`（`.NH` 后缀），用 `fin-data-index-quote` 的 `/index/quote/daily` 即可。

---

### C3a 利率 + 国债（13）— `/api/v1/tushare/rate/...`

#### `fin-data-rate-money`（7）
- `/rate/shibor` → shibor
- `/rate/shibor-quote` → shibor_quote（bank 中文名）
- `/rate/libor` → libor（curr_type=USD/EUR/JPY/GBP/CHF）
- `/rate/hibor` → hibor
- `/rate/lpr` → **shibor_lpr**（**注意非 lpr**）
- `/rate/wenzhou` → wz_index
- `/rate/guangzhou` → gz_index

#### `fin-data-rate-bond`（6）
- `/rate/yc-cb` → yc_cb（中国国债，长表，curve_type=0 到期 / 1 即期）
- `/rate/us-tycr` → us_tycr（美国国债收益率曲线，宽表）
- `/rate/us-trycr` → us_trycr（美国 TIPS 实际收益率）
- `/rate/us-tltr` → us_tltr（美国长期利率）
- `/rate/us-trltr` → us_trltr（美国长期利率均值）
- `/rate/us-tbr` → us_tbr（美国短期国债）

> Libor USD 已于 2023-06 停发；新合约用 SOFR 替代。本接口仅用于历史回溯。

---

### C3b 可转债 + 债券回购 + 柜台（11）— `/api/v1/tushare/cb/* + /bond/*`

#### `fin-data-cb`（8）
- `/cb/basic` → cb_basic
- `/cb/issue` → cb_issue
- `/cb/call` → cb_call
- `/cb/price-chg` → cb_price_chg（**ts_code 必填**）
- `/cb/share` → cb_share（**ts_code + ann_date 都必填**）
- `/cb/rate` → cb_rate（**ts_code 必填**，6 年累进利率展开 rate1-rate6）
- `/cb/daily` → cb_daily
- `/cb/factor` → cb_factor_pro

#### `fin-data-bond-otc`（3）
- `/bond/repo` → repo_daily（GC001/GC007/R007 等回购）
- `/bond/otc-quote` → **bc_otcqt**（**注意非 bond_otc_quote**）
- `/bond/otc-best-quote` → **bc_bestotcqt**（**注意非 bond_otc_quote_best**）

---

### C4 宏观（4）— `/api/v1/tushare/macro/...`

#### `fin-data-macro`（4）
- `/macro/gdp` → cn_gdp（**用 q/start_q/end_q 季度参数**）
- `/macro/sf` → **sf_month**（社融，**注意非 cn_sf**）
- `/macro/m` → cn_m（货币供应 M0/M1/M2）
- `/macro/pmi` → cn_pmi（PMI 制造业 / 非制造业 / 综合）

> CPI / PPI Tushare 此组接口未单独提供，建议走 `mx_data`（妙想）或国家统计局。

---

## 三、跨市场关键差异速查

| 维度 | A 股 | 港股 | 美股 |
|---|---|---|---|
| 代码 | `600519.SH` / `000001.SZ` | `00700.HK`（5 位数字） | `AAPL`（字母） |
| 交易所 | SSE / SZSE / BSE | HKEX | NAS / NYS / OTC |
| 涨跌停 | ±10% / ±20% / ±30%（北交所） | 无 | 无 |
| 货币 | CNY | HKD | USD |
| 财报存储 | **宽表**（一行一报告期，~150 字段） | **长表**（ind_name + ind_value） | **长表**（同港股，多 ind_type 列） |
| `report_type` | 数字编码 | Q1/Q2/Q3/Q4 字母 | Q1/Q2/Q3/Q4 字母 |
| 复权因子接口 | `adj_factor` | `hk_adjfactor` | `us_adjfactor` |
| 财年终止 | 12 月底 | 12 月底（通常） | 因公司而异（苹果 9 月） |

---

## 四、命名陷阱速查（17 处不直觉的 api_name）

按 phase 顺序，避免后续维护误用：

| 路由 | tushare api | 注意点 |
|---|---|---|
| `/stock/anns` | **anns_d** | 不是 anns |
| `/stock/limit/list` | **limit_list_d** | 涨跌停 / 炸板 |
| `/stock/limit/step` | **limit_step** | 连板梯队（与 list 名字反直觉） |
| `/stock/limit/cpt` | **limit_cpt_list** | 最强板块 |
| `/stock/limit/ths` | **limit_list_ths** | 同花顺榜单 |
| `/stock/cyq/chips` | **cyq_chips** | 筹码分布 |
| `/stock/cyq/perf` | **cyq_perf** | 胜率（与 chips 易混） |
| `/flow/block-trade` | **block_trade** | A 股大宗（非 bond_blk） |
| `/flow/ccass/stat` | **ccass_hold** | 不是 ccass_hold_stat |
| `/hk/quote/adj-factor` | **hk_adjfactor** | 不是 hk_factor / fund_adj |
| `/us/quote/adj-factor` | **us_adjfactor** | 同上 |
| `/index/member/sw` | **index_member_all** | 申万行业成分（非 sw_member） |
| `/fut/limit` | **ft_limit** | 期货涨跌停（非 fut_limit） |
| `/fut/weekly-detail` | **fut_weekly_detail** | 用 week 参数（YYYYWW），非 trade_date |
| `/rate/lpr` | **shibor_lpr** | LPR 接口实际是 shibor 前缀 |
| `/bond/otc-quote` | **bc_otcqt** | 柜台债券前缀 bc_ 而非 bond_otc |
| `/bond/otc-best-quote` | **bc_bestotcqt** | 同上 |
| `/macro/sf` | **sf_month** | 社融（非 cn_sf） |

---

## 五、其他关键设计决定

1. **A 股 `pro_bar` 不支持 HTTP**（doc_id=146）：用 `stk_factor` 替代（直接含三套复权 OHLC）。
2. **港股财报值字段**：实际是 **`ind_value`**（不是 `value`）；美股多一列 `ind_type` 与 `report_type` 表达同一概念。
3. **`stock_hsgt` type 必填**；**`hsgt_top10` ts_code 或 trade_date 二选一**；**`ggt_monthly` 用 month/start_month/end_month**（YYYYMM）非 trade_date。
4. **`hk_mins` / `opt_mins` datetime 格式**：`"2026-04-30 09:30:00"`（带空格 + 冒号），与 A 股 YYYYMMDD 不同。
5. **苹果财年终止 9 月底**：取苹果年报用 `period=20240928`/`20240929`，不是 20241231。
6. **Libor USD 已停发**（2023-06）：新合约用 SOFR 替代。Tushare libor 接口仅历史回溯。
7. **美国国债 `us_*` 系列虽中文名"国债"但实为 US Treasury 数据**，与中国国债 `yc_cb` 完全独立。
8. **南华期货指数**走 `index_daily` 接口（`.NH` 后缀），不在 fut router 里重复。
9. **systemd 重启首次启动可能失败**（router 加载耗时），但自动 retry 5s 后成功；smoke 前 sleep ≥5s。
10. **CPI / PPI 在 Tushare reference 中无独立接口**：建议走 mx_data 或国家统计局。

---

## 六、运维要点

- 所有端点统一在 `query_api.py` 注入 router，新增端点必须 `systemctl restart fin-data` 后生效。
- Token：`TUSHARE_TOKEN` 环境变量；`tushare_client_pool` 按 api_name 做 LRU 缓存，stock_basic / namechange / trade_cal 等静态接口缓存 24h。
- 响应：`{"count": N, "items": [...]}`；错误：HTTP 503 `{"error": "..."}`；NaN→None 已统一处理。
- Token 权限差异：`hk_adjfactor` / `us_adjfactor` 可能不在标配权限内（实测会 503，错误信息原样透传）。

---

## 七、文件索引

```
tushare_client_pool.py                   # 共享：连接 + 缓存 + 限速 + 心跳
tushare_routes_util.py                   # 共享：序列化 + 错误响应

# 一期 / 二期 routes
tushare_etf_routes.py                    # ETF 7（P2）
tushare_fund_routes.py                   # 公募 10（P3）
tushare_spot_fx_routes.py                # 现货+FX 4（P4）
tushare_stock_routes.py                  # A股·基础+行情 13（B1）
tushare_stock_aux_routes.py              # A股·行情辅助 15（B1.5）
tushare_fina_routes.py                   # A股·财务 13（B2 + pledge）
tushare_flow_routes.py                   # A股·资金/通道 13（B3）
tushare_hk_routes.py                     # 港股+港股通 14（B4）
tushare_us_routes.py                     # 美股 9（B5）

# 三期 routes
tushare_index_routes.py                  # 指数 15（C1）
tushare_futopt_routes.py                 # 期货+期权 12（C2）
tushare_rate_routes.py                   # 利率+国债 13（C3a）
tushare_cbbond_routes.py                 # 可转债+回购+柜台 11（C3b）
tushare_macro_routes.py                  # 宏观 4（C4）

query_api.py                             # include_router 处

# tests（一一对应）
tests/test_tushare_client_pool.py        # 13 用例
tests/test_tushare_etf_routes.py         # 15
tests/test_tushare_fund_routes.py        # 16
tests/test_tushare_spot_fx_routes.py     #  8
tests/test_tushare_stock_routes.py       # 21
tests/test_tushare_stock_aux_routes.py   # 21
tests/test_tushare_fina_routes.py        # 27
tests/test_tushare_flow_routes.py        # 21
tests/test_tushare_hk_routes.py          # 28
tests/test_tushare_us_routes.py          # 23
tests/test_tushare_index_routes.py       # 23
tests/test_tushare_futopt_routes.py      # 25
tests/test_tushare_rate_routes.py        # 24
tests/test_tushare_cbbond_routes.py      # 20
tests/test_tushare_macro_routes.py       # 15
```

---

## 八、相关全局索引

如需在 `/root/.claude/skills/` 下找 fin-data 之外的 113 个 skill（妙想 / 天天基金 / 白猪 / 搜索 / 报告等），见
**`/root/.claude/skills/INDEX.md`**（手维全局索引）。
