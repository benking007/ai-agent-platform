# 美股温度指数数据源评估

更新时间：2026-07-29

## 结论

| 数据 | 推荐源 | 免费可用性 | 本次处理 |
|------|--------|------------|----------|
| NDX 成分/权重 | Nasdaq GIDS/GIW/GIFFD | 不适合免费生产接入；需要 Nasdaq 授权/订阅 | 暂不接入，列入采购 |
| SPX 成分/权重 | S&P DJI 官方 | 不适合免费生产接入；官方 API/下载需要 Data Services 账户和认证 | 暂不接入，列入采购 |
| VIX & Put/Call | Cboe 官方 | 部分免费：VIX 历史 CSV 可用；Put/Call 当前页可读，历史 CSV 截至 2019-10-04；稳定 API/授权数据需订阅 | 暂保留 Yahoo VIX，后续可加 Cboe 日线校验 |
| Forward PE | S&P Capital IQ Estimates | 未发现免费 API；需要 Capital IQ Pro / Xpressfeed / API / Cloud 订阅 | 暂用开发样例，列入采购 |
| 信用利差 | FRED | 免费可用；官方 API 需要免费 key，官方图表 CSV 可无 key fallback | 已接入温度指数情绪组件 |

## 本次接入结果

代码变更：

- 新增 `services/fin_data/fred_client.py`
  - 优先调用 FRED Web Services：`/fred/series/observations`
  - 读取环境变量：`FRED_API_KEY`
  - 无 key 或 API 失败时，回退到官方 FRED 图表 CSV：`https://fred.stlouisfed.org/graph/fredgraph.csv?id=<series_id>`
- 更新 `services/fin_data/composite_routes/us_temperature.py`
  - 新增 `/api/v1/composite/us-temperature/credit-spreads`
  - `snapshot` 并发拉取 FRED HY/IG OAS
  - `sentiment.components[].credit_risk` 从开发样例升级为 FRED HY OAS + IG OAS 可得样本分位反向得分
  - 方法版本从 `TEMP-1.0.0` 升级为 `TEMP-1.0.1`
- 更新 `services/fin_data/tests/test_route_hardening.py`
  - 快照测试注入固定 FRED 样本，避免测试访问外网
  - 新增信用利差评分方向测试

本机验证：

- 当前环境：`FRED_API_KEY=missing`
- FRED 官方 API 无 key 实测返回 400：`Variable api_key is not set`
- FRED CSV fallback 实测成功：
  - HY OAS `BAMLH0A0HYM2` 最新：2026-07-27 = 2.81
  - IG OAS `BAMLC0A0CM` 最新：2026-07-27 = 0.81
- 路由烟测：
  - `/api/v1/composite/us-temperature/credit-spreads?limit=30` 返回 200
  - `/api/v1/composite/us-temperature/snapshot?index=SPX` 曾成功返回 200，信用风险组件来源为 `fred_graph_csv:hy_oas,fred_graph_csv:ig_oas`
  - 最终复测时完整 snapshot 返回 503，detail 为 Yahoo `http_429`，属于现有 Yahoo 行情/VIX 依赖的限流问题；FRED 子路由仍返回 200
- 测试：
  - `.venv/bin/python -m pytest services/fin_data/tests/test_route_hardening.py -q`
  - 结果：17 passed

## 1. FRED 信用利差

评估：免费可用，适合生产接入。

官方状态：

- FRED Web Services 要求 API key；key 是 32 位小写字母数字串。
- 本次需要的两个系列在 FRED 有公开页面：
  - `BAMLH0A0HYM2`：ICE BofA US High Yield Index Option-Adjusted Spread
  - `BAMLC0A0CM`：ICE BofA US Corporate Index Option-Adjusted Spread
- FRED 页面说明这两个 ICE BofA OAS 系列从 2026 年 4 月起只保留 3 年观察值；更长历史需到 ICE 源头。

接入建议：

- 生产环境配置：
  - `export FRED_API_KEY="<registered_fred_key>"`
- 保留 CSV fallback：
  - 能在 key 缺失时保证页面和监控可用
  - 响应里会标记 `source=fred_graph_csv` 和 `api_key_configured=false`
- 温度指数用途：
  - 当前接到“美股情绪温度”的 `credit_risk` 子因子
  - 方向：HY/IG OAS 分位越低，风险偏好越强，得分越高
  - 样本：代码请求最多 1260 条最近观察值；FRED 官方页面提示这两个 ICE 系列从 2026 年 4 月起只保留 3 年观察值，因此实际样本以 FRED 返回为准
  - 合成：HY OAS 权重 70%，IG OAS 权重 30%

官方链接：

- https://fred.stlouisfed.org/docs/api/api_key.html
- https://fred.stlouisfed.org/docs/api/fred/series_observations.html
- https://fred.stlouisfed.org/series/BAMLH0A0HYM2
- https://fred.stlouisfed.org/series/BAMLC0A0CM

## 2. Cboe VIX & Put/Call

评估：部分免费，但不建议把网页抓取作为长期生产 API。

可免费使用的部分：

- VIX 历史日线 CSV 可直接下载，更新到当前交易日附近。
- Daily Market Statistics 页面展示当前 Total / Index / Equity / ETP / VIX / SPX+SPXW Put/Call Ratio。
- 历史 Put/Call CSV 可下载，但本次实测公开文件只到 2019-10-04。

本机实测：

- `https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv`
  - 成功；最新行包含 2026-07-28 VIX close = 18.21
- `https://cdn.cboe.com/resources/options/volume_and_call_put_ratios/totalpc.csv`
  - 成功；最后一行 2019-10-04
- `https://cdn.cboe.com/resources/options/volume_and_call_put_ratios/vixpc.csv`
  - 成功；最后一行 2019-10-04

付费/许可点：

- Cboe DataShop All Access API 是订阅产品。
- Cboe 页面说明 live/delayed index prices 需要 CSMI subscription；OPRA/CTA/UTP 等也会有对应订阅。
- Trial subscriptions 不适合 SIP data access。

接入建议：

- 短期：
  - 保留现有 Yahoo VIX 快照
  - 可新增 Cboe VIX 历史 CSV 作为日线校验源
  - 不建议当前抓 Daily Market Statistics HTML 做生产 Put/Call
- 生产：
  - 若需要稳定、授权、可追溯的 Put/Call 和延迟/实时指数价格，采购 Cboe DataShop / All Access API，并确认 CSMI/OPRA 权限。

官方链接：

- https://www.cboe.com/tradable-products/vix/vix-historical-data
- https://www.cboe.com/markets/us/options/market-statistics/daily/
- https://www.cboe.com/us/options/market_statistics/historical_data/
- https://datashop.cboe.com/cboe-all-access-api

## 3. Nasdaq GIDS / GIW / GIFFD（NDX 成分/权重）

评估：没有发现可直接免费生产使用的官方 API。

官方状态：

- GIDS 提供 Nasdaq 指数、ETP 及第三方指数的实时和历史数据，并支持 Direct Feeds、Data Providers、Cloud Delivery。
- GIW 是 web-based index delivery service，订阅者可看 Nasdaq Global Indexes 的成分和权重。
- GIFFD 是 premium index delivery service，提供更完整的权重、公司行动、proforma 文件和自定义日报。
- Nasdaq Trader 页面明确写明接入 GIDS/GIW 需提交 Data Feed Request Form、Nasdaq Global Data Agreement 等，并需 prior approval。
- Nasdaq 页面说明用于基金/产品/策略 benchmark 的 Nasdaq Data 需要 appropriate license。

接入建议：

- 生产需要采购 Nasdaq Global Index Data：
  - 至少 GIW/GIFFD 覆盖 NDX 成分与日权重
  - 若需要自动化：索取 GIW secure web service spec 或 GIFFD SFTP spec
  - 明确 internal use / external redistribution / benchmark use 权限
- 暂不建议用非官方成分列表替代，因为温度指数的市场宽度因子需要可审计的权重和成分历史。

官方链接：

- https://www.nasdaq.com/solutions/global-indexes/data
- https://www.nasdaq.com/solutions/global-indexes/data/gids
- https://www.nasdaq.com/solutions/global-indexes/data/giffd
- https://www.nasdaqtrader.com/Trader.aspx?id=realtimeindexes

## 4. S&P DJI 官方（SPX 成分/权重）

评估：没有发现可直接免费生产使用的官方 API。

官方状态：

- S&P DJI API Data Solutions 提供 EOD index level data、constituents、corporate actions/index events、fundamental data。
- 官方说明访问 API 需要 S&P DJI Data Services account；未认证请求会被拒绝；每个请求需要 header token，使用 OAuth。
- Data & Index Licensing 页面说明 index data packages 是 subscription，层级包括 index、constituent、corporate action information。
- SPICE 是面向客户端的 web 平台，可以下载 index-level / constituent-level / corporate action data。

接入建议：

- 生产需要采购 S&P DJI Data Services 或 SPICE/API 权限：
  - SPX 当前成分和权重
  - 历史成分/权重
  - corporate actions、adds/drops、rebalance/proforma 文件
- 若温度指数宽度因子要正式上线，应优先采购 constituent-level 历史数据，而不是抓网页。

官方链接：

- https://www.spglobal.com/spdji/en/landing/topic/api-data-solutions/
- https://www.spglobal.com/spdji/en/about-us/data-index-licensing/
- https://www.spglobal.com/spdji/en/landing/topic/spice/
- https://www.spglobal.com/spdji/en/documents/brochure/brochure-api-data-solutions.pdf

## 5. Forward PE（S&P Capital IQ）

评估：没有发现免费 API；需要订阅。

官方状态：

- S&P Capital IQ Estimates 可通过 Capital IQ Pro、Xpressfeed、Excel、API 或 Cloud 获取。
- Estimates 覆盖 20,000+ 公司，提供 3-5 年预测期，并支持 daily / intraday feeds。
- Capital IQ Pro 页面说明访问 Capital IQ Estimates metrics、Visible Alpha Estimates、公司财务和市场数据属于平台/订阅能力。

接入建议：

- 若要官方 Forward PE：
  - 采购 S&P Capital IQ Estimates / Capital IQ Pro API / Xpressfeed
  - 确认是否允许指数级聚合、缓存、内部展示、外部展示
  - 索取 EPS/Forward PE 字段、历史快照、point-in-time 权限
- 低成本过渡：
  - 个股可继续利用现有 Yahoo/yfinance 的 `forwardPE` 字段做粗略观察
  - 指数 Forward PE 不建议用非授权网页拼接作为正式生产口径

官方链接：

- https://www.spglobal.com/market-intelligence/en/solutions/products/estimates
- https://www.spglobal.com/market-intelligence/en/solutions/products/sp-capital-iq-pro
- https://www.marketplace.spglobal.com/en/solutions/api-solutions-%2861953ac7-ea64-4fac-926a-feb7f846c2be%29
- https://www.marketplace.spglobal.com/en/datasets/s-p-capital-iq-estimates-%281%29

## 采购优先级

1. FRED：无需采购，注册免费 key 并配置 `FRED_API_KEY`。
2. S&P DJI SPX constituents：高优先级。没有这个，SPX 宽度因子无法生产化。
3. Nasdaq GIW/GIFFD NDX constituents：高优先级。没有这个，NDX 宽度因子无法生产化。
4. S&P Capital IQ Estimates：中高优先级。决定估值因子的生产可信度，尤其 Forward PE。
5. Cboe DataShop / All Access API：中优先级。若只用 VIX 日线，免费 CSV 足够；若要稳定 Put/Call、实时/延迟指数和可授权再展示，需要采购。

## 后续待办

- 配置 `FRED_API_KEY` 后验证 `fred_api` 路径，并确认生产日志不输出 key。
- 决策是否把 Cboe VIX 历史 CSV 接为 Yahoo VIX 的日线校验源。
- 与 Nasdaq / S&P DJI / S&P Capital IQ / Cboe 联系，索取：
  - 数据字段字典
  - API/SFTP 技术规格
  - 历史范围
  - 延迟/实时区分
  - internal use、external redistribution、benchmark use 权限
  - 月费、最低合约期、试用条款
