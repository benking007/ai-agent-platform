# A 股日频三件套：mirror 是缓冲，market 是事实源

对外公共 HTTP 前缀是 `/api/v1/findata`；`/api/v1/tushare` 是过渡期兼容别名，同一 handler。品牌与读源正交，见 [findata-http-brand.md](./findata-http-brand.md)。L5 主依赖范围见 [l5-main-dependency-whitelist.md](./l5-main-dependency-whitelist.md)。

2026-10-24（Asia/Shanghai）只读差分：最近 5 个 mirror 全日上，`mirror_a_daily` / `mirror_a_daily_basic` / `mirror_adj_factor` 相对 `market_*`（经 `core_instruments`，SH/SZ/BJ）的 `mirror_only` 都是 0。10 月 8 日之后 mirror 当日只剩几十只甚至个位数，主表仍是全日覆盖。产品读不能再默认 mirror。

`mirror_*` 不退役：它继续作为 `/api/v1/findata/...`（及 `/api/v1/tushare/...` 别名）透传的 Tushare 额度缓存（`get_or_fetch`），与产品读 `market_*` 不互相取代。产品面 / 透传面清单与三源 sole-writer 见 [api-contract-product-vs-tushare-passthrough.md](./api-contract-product-vs-tushare-passthrough.md)。

不改这些运维开关：`a_eod_bundle.enabled`、`FIN_DATA_READ_SOURCE`、`FIN_DATA_A_SHARE_API_CANONICAL_SINK`。红 K 历史补洞仍不读 `FIN_DATA_A_SHARE_RED_K_FILL_READ`。不删 mirror 表。

## 读

| 接口（公共路径 findata；`/api/v1/tushare/...` 为同一 handler 别名） | 变量 | 不设置时 |
| --- | --- | --- |
| `GET /api/v1/findata/stock/quote/daily` | `FIN_DATA_A_SHARE_QUOTE_DAILY_READ` | `mirror`。生产 2026-10-23 起环境变量为 `market` |
| `GET /api/v1/findata/stock/daily-basic` | `FIN_DATA_A_SHARE_DAILY_BASIC_READ` | `market`（`market_daily_basic`） |
| `GET /api/v1/findata/stock/quote/adj-factor` | `FIN_DATA_A_SHARE_ADJ_FACTOR_READ` | `market`（`market_adj_factor`，仅 A 股这个路由） |

`market` 成功时响应带 `_read_source=market`，不调用 `get_or_fetch`，不写库。最新交易日 mirror 有键而主表没有，或当日可比列不一致，返回 503，不打上游。两边都空则 200 和空 `items`。显式 `mirror` / `shadow` / `off` 才是遗留读。`canonical` 不是这些开关的合法值。

## 写

A 股 `a_daily` / `a_daily_basic` / `adj_factor` 的 dual-write：canonical upsert 失败时，本批 mirror 与主表一起回滚，失败审计单独提交。拉取状态以 `fail:` 开头。`a_eod_bundle` 因此失败，不推进 `ALL` 水位。不能出现「接口或任务报成功，而 `market_*` 是空的」。

`partial`（未映射代码）仍提交已映射的主表行，任务不是干净成功，不推进 `ALL` 水位。港股、美股、申万仍是 mirror-first。21:00 混跑不因 A 股失败停掉港股和申万。只刷新 A 股三源且 canonical 非 ok 时，`POST /api/v1/mirror/refresh` 返回 503。

## P1 硬门（2026-10-24）

不打开 `a_eod_bundle`，不设 `FIN_DATA_READ_SOURCE=canonical`，不设 `API_CANONICAL_SINK`。

1. **列完整性**：全市场 `a_daily_basic` / incremental 写完后，对当日沪深京个股统计 `close` / `turnover_rate_f` / `source`（列存在时）非空率。低于 0.99 → 任务 FAILED，不推进游标或 `ALL` 水位，与 #94 fail-loud 对齐。`ps_ttm` 已知上游会空约几十行，只 warn，不单独把整天打成失败。
2. **空壳重建**：`migrate_phase1.py` / `execute_schema` 在非显式 `FIN_DATA_ENV=dev|test|ci` 且未设 `FIN_DATA_ALLOW_MARKET_SHELL_RECREATE=1` 时，拒绝 `DROP` 或对空/缺失 `market_*` 做 `CREATE`。已有数据的 `CREATE TABLE IF NOT EXISTS` 仍可走。
3. **晚间 QC**：`ops_quality_daily_check` 增 `daily_basic_columns` 与 `a_share_mirror_only`。三表 `mirror_only>0` 只在 mirror 当日像全日（约 >=5000）时 fail；稀疏 mirror 不当硬失败。检查只读。
