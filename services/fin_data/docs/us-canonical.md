# US daily canonical sync

> ⚠️ 时效性说明（2026-09-30）
> 本文保留历史决策与规划原文；旧限频、US 日线只能逐证券及据此估算的调用量、耗时不再作为当前同步依据，其他历史内容不变。
> `hk_daily` 以 0.3s 间隔连续调用 6 次全部成功，旧“1 次/分钟～1 次/小时硬限频”假设不成立；按 `trade_date` 一次拉当天全市场，正常每日 cron 无该限频瓶颈。（2026-09-30 实测更新）
> `us_daily` 单页 8,000 行且支持 `offset`；实测 `2026-09-28` 数据 3 页拉全 17,913 只、约 4.5s。同步口径为按日分页 `per_trade_date_paged`，旧“最多 6,000 行、不能覆盖完整 universe、必须逐证券／per_symbol_full_universe”结论错误；一个交易日可需多次分页请求。（2026-09-30 实测更新）
> 本轮确认的 `jobs/rate_limit.py` 配置口径为 `us_daily` 60/min、1.2s，`hk_daily` 1/min、3600s；这是本地节流配置，不是上游硬限频，正常每日同步无实际约束。本文不据此推断历史回补的吞吐上限，亦不将日线实测外推至复权因子等接口。

## Scope

The first US-daily batch is implemented in `sync/us_daily.py` and is called by
the explicit-symbol US branch in `jobs/handlers.py`. It does not change the
current policy that skips an overseas whole-market run when no symbols are
specified.

## Flow

For each instrument the adapter:

1. resolves an inclusive start date from the source-specific watermark;
2. falls back to the global `MAX(market_daily_kline.trade_date)` when the
   watermark table/key cannot be read;
3. fetches in strict Tushare → Yahoo → Google order;
4. validates and normalizes OHLCV rows;
5. idempotently upserts `market_daily_kline` and `mirror_us_daily` in one
   transaction;
6. advances `last_complete_date` only after both writes succeed.

The key format is `us_daily::US::<instrument>::<source>`, for example
`us_daily::US::AAPL::yahoo`. The same source is also stored in the watermark
table's `source` column.

Direct Yahoo and Google HTTP calls always use `(connect, read) = (5, 15)`
seconds. Only connection and timeout failures are retried, with at most three
attempts. Empty, stale, malformed, and HTTP-error responses move to the next
source without advancing a watermark.

## Writes and rollout compatibility

Canonical and mirror writes use unique-key upserts. Mirror rows persist
`source`, `fetched_at`, and `as_of`; the mirror create-table declaration now
contains these columns for new installations.

No DDL is executed by this adapter. Existing deployments must add the three
mirror metadata columns before enabling this path. The `watermark` table may be
rolled out later: a missing table or failed watermark read/write is logged and
does not block the canonical/mirror data transaction.

## Verification

The mock suite in `tests/test_us_daily_sync.py` covers fallback order, HTTP
retry boundaries, dual writes and metadata, missing-watermark fallback,
failure/empty no-advance behavior, and idempotency. It creates only temporary
SQLite tables and injects all upstream responses.
