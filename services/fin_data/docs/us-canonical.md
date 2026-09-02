# US daily canonical sync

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
