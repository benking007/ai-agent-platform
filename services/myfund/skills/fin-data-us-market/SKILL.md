---
name: fin-data-us-market
description: 美股大盘聚合/温度/情绪（composite 层 8 端点）——美股市场一览看板（指数/板块/个股/VIX/Put-Call/美债/新闻 + 规则解读）、AI 市场回顾、美股温度（估值分位/200日均线宽度/波动/回撤五因子）、看跌看涨比、信用利差、SPY 持仓、美股情绪与 QDII 风险因子。当用户问「美股整体怎么样/今天美股/美股大盘」「美股温度/标普温度/纳指估值分位」「市场宽度/站上200日线比例」「Put-Call 比」「高收益债信用利差」「美股情绪/恐慌贪婪」「QDII 基金跟踪风险」时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置；统一前缀 /api/v1/composite。
---

# fin-data-us-market（美股大盘聚合 / 温度 / 情绪）

## 何时使用

- 用户问**美股大盘概况**：「美股整体怎么样」「今天美股行情」「美股市场一览」「美股怎么走」
- 用户问**市场回顾**：「写一段今天美股市场回顾」「美股今天发生了什么」
- 用户问**美股温度/估值**：「美股温度多少」「标普/纳指温度」「美股估值分位」「PE 处于什么位置」
- 用户问**市场宽度/广度**：「站上 200 日均线的比例」「美股市场宽度」
- 用户问**期权/信用情绪**：「Put/Call 比」「看跌看涨比」「高收益债信用利差」
- 用户问**美股情绪/QDII**：「美股情绪怎么样」「恐慌贪婪」「QDII 基金跟踪风险」

数据源：腾讯实时（指数/ETF/个股）/ Tushare（国际指数日线、美债曲线）/ FRED（VIX、美元指数、信用利差、避险指标）/ CBOE（Put/Call 日度）/ SSGA（SPY 持仓日度 xlsx）/ 蛋卷基金（SP500 估值分位）/ 东财 7×24 快讯（新闻过滤）。

---

## API（Base URL 以配置为准，默认 http://localhost:8000，前缀 /api/v1/composite）

### 美股市场一览看板（us_market_board.py）

#### `GET /us-market-board/overview` — 美股一览看板（首查这个）
无参。聚合指数/VIX/Put-Call/温度/美债/板块/个股/新闻 + 规则解读。缓存：成功 5min / 失败 60s。

顶层字段：`success`、`as_of`（北京时）、`us_trade_date`（美东最近交易日）、`market_open`（粗判美股是否盘中，仅标注）、`items`、`blocks`（规则解读卡片）、`notes`（数据源标注）、`meta`。

`items` 关键字段：

| 字段 | 说明 |
|------|------|
| `indices[]` | DJI/SPX/IXIC/NDX/RUT/SOX 六指数：`price`、`change`、`change_pct`、`pct_5d`、`pct_20d`、`pct_ytd`、`source`（腾讯实时 / Tushare 日线标注；SOX 为 SMH ETF 代理） |
| `vix` | `value`、`date`、`percentile_5y`（5 年分位）、`zone`（极低/低位/中性/偏高/高位）、`source`（FRED T+1） |
| `pcr` | 复用 us-temperature/put-call-ratio（CBOE T+1）；聚合链路里可能为空，直连子端点正常 |
| `temperature` | `temperature`（0-100）、`zone_label`、`quality_grade`、`date`、`sentiment_score`、`sentiment_zone` |
| `rates` | `y2`/`y10`/`y30`、`spread_10_2`、`tlt_pct`、`hyg_pct`、`dxy`、`dxy_date`、`source`（Tushare us-tycr T+1；DXY 滞后数日） |
| `sectors[]` | 11 个 Select Sector SPDR：`symbol`（XLK/XLF/…）、`name`、`price`、`change_pct`、`rel_spx`（相对标普超额） |
| `stocks` | `gainers[]` / `losers[]`（Mag7+ 权重股：`symbol`、`name`、`price`、`change_pct`） |
| `news[]` | 东财全球快讯关键词过滤：`title`、`summary`（截断 160 字）、`time`；可能为空 |

`blocks[]`：规则解读卡片，每项 `card`（indices/trend/sentiment/rates/sectors）、`label`、`text`（中文解读）、`tone`（bullish/bearish/neutral）。覆盖：大盘当日、半导体 vs 大盘、广度（罗素 vs 标普）、中期趋势、VIX、Put/Call、市场温度、利率环境、曲线形态、美元、板块轮动。

#### `GET /us-market-board/ai-summary` — AI 市场回顾
无参。LLM 生成 100-200 字中文「今日美股市场回顾」（先取 overview，可能较慢）；LLM 失败降级规则拼接。缓存：成功 30min / 失败 120s。

返回：`success`、`date_label`、`summary`（正文）、`fallback`（true=降级规则摘要）、`note`。

### 美股温度（us_temperature.py，router prefix = /api/v1/composite/us-temperature）

#### `GET /us-temperature/snapshot` — 温度快照（美股温度主端点）
| 参数 | 必填 | 说明 |
|------|------|------|
| `index` | ❌ | SPX / NDX，默认 SPX（非法值 400） |

温度 0-100（区间标签：极寒[0,20) / 偏冷[20,40) / 中性[40,60) / 偏热[60,80) / 过热[80,100]）。加权：估值 0.60 + 趋势 0.15 + 宽度 0.10 + 波动 0.10 + 回撤 0.05。估值口径：SPX 用蛋卷 SP500 PE(TTM) 及 10 年分位（回退 Yahoo 价 + 维护的 SP500 TTM EPS）；NDX 用 QQQ PE 代理/价格分位。

关键返回字段：

| 字段 | 说明 |
|------|------|
| `temperature` / `temperature_label` / `zone` | 温度分与区间（zone: key/label/min/max） |
| `factors` | 五因子：`valuation`/`trend`/`market_breadth`（兼容别名 `breadth`）/`volatility`/`drawdown`，各含 `score`/`valid`/`quality`/`source`/`raw` |
| `valuation` / `percentiles` | `pe_ttm`、`forward_pe`、`source`；`percentiles` 1y/5y/10y PE 分位 + `forward_pe_10y` |
| `vix` | `value`、`band`（平静乐观/中性/开始紧张/剧烈波动/罕见恐慌/极端冲击）、`date` |
| `sentiment` | 0-100 情绪分 + `zone`（极端恐惧/恐惧/中性/贪婪/极端贪婪）+ `components[]`（六维：market_momentum 0.25、market_breadth 0.20、volatility 0.20、options_sentiment 0.15、credit_risk 0.10、safe_asset_preference 0.10，各含 score/valid/weight/source/direction/note）+ `method` |
| 其他 | `level`（指数点位）、`daily_change(_pct)`、`date`、`quality_grade`、`valid`/`publishable`、`retrievalMode`（realtime/db_cache/stale_fallback）、`_cached`、`_from_db`、`dateGate`、`formula_disclosure` |

缓存：DB 快照（3 日窗口，读库优先）+ 内存热缓存 60s；首次冷启动会全量拉 Yahoo/FRED/SSGA，较慢，之后走 db_cache 很快。

#### `GET /us-temperature/breadth` — 市场宽度
| 参数 | 必填 | 说明 |
|------|------|------|
| `index` | ❌ | SPX / NDX，默认 SPX |
| `limit` | ❌ | 用于 Yahoo MA200 的持仓数，10-500，默认 100（NDX 上限 100） |

SPX 用 SPY 官方持仓 top100 权重（SSGA 日度 xlsx）+ Yahoo 200 日均线；NDX 用 QQQ 持仓。返回：`success`、`index`、`date`、`breadth`（0-1）、`above_200dma_pct`、`sample_count`、`universe_count`、`total_holdings`、`source`、`quality`、`method`、`note`、`_from_db`、`_cached`。缓存 30min（另有 DB 快照）。

#### `GET /us-temperature/put-call-ratio` — 看跌看涨比
无参。Cboe 全市场总 Put/Call（T+1）。返回：`success`、`date`、`total_put_volume`、`total_call_volume`、`pcr_ratio`、`pcr_5d_ema`、`temperature_score`、`source`（cboe_daily）、`source_url`、`quality`、`note`、`history[]`（date/volumes/pcr_ratio）。失败返回 503；缓存 6h。

#### `GET /us-temperature/credit-spreads` — 信用利差
| 参数 | 必填 | 说明 |
|------|------|------|
| `limit` | ❌ | 每序列观测数，30-5000，默认 1260 |

FRED 两条利差序列：`hy_oas`（BAMLH0A0HYM2 高收益债 OAS）、`ig_oas`（BAMLC0A0CM 投资级 OAS）。返回：`success`、`source`（fred）、`sourceAsOf`、`series`（{hy_oas, ig_oas}，各含 `success`/`observations[{date,value}]`/`name`/`sourceAsOf`）、`successful_series`、`errors`。失败返回 503；缓存 6h。

#### `GET /us-temperature/spy-holdings` — SPY 持仓
无参。SPY ETF 最新持仓（State Street 日度 xlsx）。返回：`success`、`date`、`total_holdings`、`stocks[]`（`ticker`/`name`/`weight`/`shares`/`price`）、`source`（spy_etf）、`source_url`、`generated_at`。失败返回 503。

### 美股情绪 + QDII 风险（us_sentiment.py）

#### `GET /us-sentiment` — 美股情绪 + QDII 风险因子
| 参数 | 必填 | 说明 |
|------|------|------|
| `window` | ❌ | 历史窗口天数，15-120，默认 30 |

信号维度：① US 指数动能（SPX/IXIC 5/20 日涨跌 + 趋势）；② US 波动率（IXIC 5 日收益率标准差替代 VIX）；③ QDII 基金压力（024239.OF 华夏全球科技先锋 / 013309.OF 易方达恒生科技联接 / 022184.OF 富国全球科技互联网：NAV 与基准 5 日相关 + 累积偏离）；④ 中美联动（SPX vs 上证 XIN9 相关）；⑤ 综合 US 情绪分（0-100，纳指 5 日涨跌驱动）+ QDII 风险等级。

返回：`scope`、`as_of`、`window_days`、`us_momentum`（spx_latest/ixic_latest/dji_latest、spx_5d_pct/spx_20d_pct、ixic_5d_pct/ixic_20d_pct、`trend`（STRONG_UP/UP/DOWN/SHARP_DOWN/FLAT）、n_samples）、`us_volatility`（ixic_vol_5d_pct/ixic_vol_20d_pct、`flag`（HIGH/NORMAL））、`us_sentiment_score`、`qdii_funds[]`（code/name/latest_nav/latest_nav_date/corr_5d/corr_20d/cumulative_divergence_pct/`track_flag`（OK/FAIL））、`cn_us_linkage`（spx_vs_xin9_corr_5d/20d、note）、`alert`（level: OK/WARN/DANGER + messages）、`thresholds`（vol_high_pct=3.0 / corr_fail=0.3 / drop_alert_pct=-5.0）。

告警阈值：IXIC 5 日波动 > 3% → 高波动；QDII 基金 5 日相关 < 0.3 → 跟踪失效；SPX 5 日跌幅 < -5% → 美股急跌。**无缓存**，每次实时拉 Tushare 指数日线 + 3 只基金净值，实测较慢（见下）。

---

## 典型问法 → 端点

| 用户问法 | 端点 |
|---------|------|
| 美股整体怎么样/一览/行情如何 | us-market-board/overview |
| 写一段美股市场回顾 | us-market-board/ai-summary |
| 美股温度/标普温度/纳指温度/估值分位 | us-temperature/snapshot?index=SPX（或 NDX） |
| 市场宽度/站上 200 日均线比例 | us-temperature/breadth?index=SPX |
| 看跌看涨比/Put Call | us-temperature/put-call-ratio |
| 高收益债/信用利差 | us-temperature/credit-spreads |
| SPY 持仓/重仓股 | us-temperature/spy-holdings |
| 美股情绪/恐慌贪婪/QDII 基金风险 | us-sentiment?window=30 |

---

## 实测记录（2026-08-23 21:10 北京时，curl --max-time 40）

- `GET /us-market-board/overview` → **200，10.85s，4.8KB**。实测：`us_trade_date=2026-08-21`、`market_open=false`；SPX 7674.37 +0.43%（5日 -1.43% / 20日 +3.54% / YTD +12.11%）；VIX 16.01（5 年分位 30.9，低位）；标普温度 67.2 偏热（sentiment_score 74.5 贪婪）；10Y 4.74%（spread_10_2 0.50）；`blocks` 8 条规则解读；`news` 当日为空。
- `GET /us-temperature/snapshot?index=SPX` → **200，0.86s，16KB**（db_cache 命中）。实测：temperature 67.2 / 偏热 / quality B+；因子 valuation 60.0（PE_TTM 25.41、forward PE 20.79、10y 分位 60.0）、trend 73.2、breadth 79.0、volatility 77.5、drawdown 92.0；sentiment 74.5 贪婪（六维齐全）。
- `GET /us-sentiment?window=30` → **40s 客户端超时（curl exit 28，size 0）**；`?window=15` → **200，15.5s，2KB**。实测：us_sentiment_score 37.7、trend DOWN；alert DANGER（024239.OF 与 022184.OF 跟踪失效，5 日相关 < 0.3）；cn_us_linkage 偏独立。**该端点无缓存且依赖 Tushare，耗时长，尽量用小 window，并如实告知用户耗时。**
- `GET /us-temperature/put-call-ratio` → **200，0.003s（缓存）**。pcr_ratio 0.72（2026-08-21，T+1）、pcr_5d_ema 0.8074、temperature_score 83.8。
- `GET /us-temperature/breadth?index=SPX` → **200，0.17s（库缓存）**。breadth 0.79、above_200dma_pct 79.0、sample 100/500、source spy_etf+yahoo_finance:top_weight_ma200。

---

## 注意事项

- **口径如实**：指数/ETF/个股为腾讯行情（收盘后为最近收盘价）；VIX/美元为 FRED（T+1 或滞后数日，DXY 滞后明显）；Put/Call 为 CBOE 日度（T+1）；美债为 Tushare Treasury（T+1）；费城半导体为 SMH ETF 代理。回答用户时按 `notes` / `source` 字段如实转述，禁止把滞后数据说成实时。
- **overview 的 news 可能为空**（关键词过滤后无命中属正常）；`items.pcr` 聚合链路中可能为空，直连 `us-temperature/put-call-ratio` 验证。
- **snapshot 冷启动慢**：首次调用会全量拉 Yahoo 10y 历史/FRED/SSGA 持仓，可能数十秒；后续走 DB 快照 + 内存缓存（实测 0.86s）。温度仅 SPX/NDX 两档，非法 index 返回 400。
- **ai-summary 可能较慢**：内部先取 overview 再调 LLM；失败自动降级规则摘要（`fallback: true`），不要因慢而误判为故障。
- **us-sentiment 无缓存且慢**：依赖 Tushare 国际指数日线 + 基金净值，实测默认 30 天窗口超 40s；建议 window=15 或明确告知用户需等待。QDII 列表固定 3 只，`track_flag=FAIL` 表示基金与指数脱钩（5 日相关 < 0.3），不代表指数本身异常。
- **与相邻 skill 分工**：fin-data-us-quote 是美股原子行情（个股/指数日线）；fin-data-us-backtest 是 200 日均线牛熊回测；fin-data-us-fina 是美股财务。本 skill 是**市场层面聚合/温度/情绪**视角，不重复个股字段。
- 看板数据仅供研究参考，不构成投资建议。
