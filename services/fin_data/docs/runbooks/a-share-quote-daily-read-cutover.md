# A 股按接口读切换（ADR 0006 Phase 3）

每个接口一个开关，默认关闭，对外仍读 mirror。双写还在：15:10、16:40、22:10 的 incremental，以及 21:00 的 mirror 刷新，都不要停。不要把 `a_eod_bundle.enabled` 改成 1。不要设置 `FIN_DATA_READ_SOURCE=canonical`。不要设置 `FIN_DATA_A_SHARE_API_CANONICAL_SINK`。

云端变更不连生产库，也不改生产进程环境。下面的核对用只读账号；打开开关是运维在生产进程环境里做的事，不在仓库配置里做。

2026-10-23 生产已经把 `FIN_DATA_A_SHARE_QUOTE_DAILY_READ` 设成 `market`。2026-10-24 起 `daily-basic` 和 A 股 `adj-factor` 的代码默认就是 `market`：不设置即读主表，显式 `mirror` 才回到旧路径。mirror 是缓冲，`market_*` 是 A 股日频三件套的事实源。见 [a-share-daily-triad-authority.md](../a-share-daily-triad-authority.md)。

## 开关

| 变量 | 谁读 | 默认 |
| --- | --- | --- |
| `FIN_DATA_A_SHARE_QUOTE_DAILY_READ` | `GET /api/v1/tushare/stock/quote/daily` 的单 `ts_code` 窗口 | 不设置 = `mirror`。生产 2026-10-23 起为 `market` |
| `FIN_DATA_A_SHARE_DAILY_BASIC_READ` | `GET /api/v1/tushare/stock/daily-basic` 的单 `ts_code` 窗口，且不传 `fields` | 不设置 = `market`。显式 `mirror` 才回退 |
| `FIN_DATA_A_SHARE_ADJ_FACTOR_READ` | `GET /api/v1/tushare/stock/quote/adj-factor` 的单 `ts_code` 窗口。港股、美股复权因子不读 | 不设置 = `market`。显式 `mirror` 才回退 |
| `FIN_DATA_A_SHARE_RED_K_FILL_READ` | 还不读 | 设了也没有效果 |

`quote/daily` 认这些值：

- 不设置、空、`mirror`、`shadow`、`off`：现有 `get_or_fetch`。返回 mirror 行，shadow 照旧并行探测。缺口仍会补 mirror。A 股这条默认不写主表（`FIN_DATA_A_SHARE_API_CANONICAL_SINK` 保持关闭）。
- `market`：读 `a_daily` 的 canonical 投影，也就是 `market_daily_kline` 经 `core_instruments` 投影成 Tushare 列。不调用 `get_or_fetch`，不写 mirror，不写主表。
- 其他值，包括 `canonical`：这个接口的单代码窗口返回 503 `invalid_a_share_quote_daily_read_flag`。`canonical` 只属于进程级 `FIN_DATA_READ_SOURCE`，不能拿来切这一个接口。

只传 `trade_date`、或 `ts_code` 里带逗号的请求不看这个开关，仍打上游。

`GET /api/v1/mirror/stats` 的 `a_share_route_reads` 能看到进程里的解析结果。`stock_quote_daily`、`stock_daily_basic`、`stock_quote_adj_factor` 的 `wired` 是 `true`。红 K 的 `wired` 仍是 `false`，`effect` 是 `ignored`。

`daily-basic` 和 A 股 `adj-factor` 认同一组值，错误码把 `quote_daily` 换成 `daily_basic` 或 `adj_factor`。和 quote/daily 不同的是：**不设置 = `market`**。

- 不设置、或显式 `market`：读该数据集的 canonical 投影。`daily-basic` 是 `market_daily_basic`，复权因子是 `market_adj_factor` 里与请求 `ts_code` 对应的行。不调用 `get_or_fetch`，不写 mirror，不写主表。成功时 `_read_source=market`。最新交易日 mirror 有而投影没有，或当日可比列不一致，返回 503，不打上游。
- 空、`mirror`、`shadow`、`off`：现有 `get_or_fetch`。这是遗留读，不是产品默认。
- 其他值，包括 `canonical`：单代码窗口返回 503，`invalid_a_share_daily_basic_read_flag` 或 `invalid_a_share_adj_factor_read_flag`。

`daily-basic` 传了 `fields` 时不看开关，仍打上游。只传 `trade_date`、或 `ts_code` 里带逗号，同样不看开关。

## 打开之前对什么

先连续 5 个 A 股开市日通过，再考虑把这一个接口拨到 `market`。没通过就保持默认。

1. 键差。只读，不要加 `--apply`：

   ```bash
   cd services/fin_data
   python3 scripts/reconcile_a_share_daily_gap.py \
     --dates YYYYMMDD,YYYYMMDD,YYYYMMDD,YYYYMMDD,YYYYMMDD \
     --datasets a_daily
   ```

   五个日期换成 `core_trade_calendar` 上不晚于今天的开市日。每个日的 `mirror_only` 都要是 0。`market_only` 只看，不挡。这是上市个股宇宙，不是整张 `market_daily_kline`。

2. 业务列。请求路径上的 shadow 审计和运行时用的是同一套比较（OHLCV、`pre_close`、`change`、`pct_chg`、`vol`、`amount`）。`a_daily` 与 `hk_daily` 共用 `compare_rows`。

   行数上限来自调用方的 `limit`，不是审计里写死的 250。onepage 展示窗是 `DISPLAY_WINDOW = 250`，K 线源是 `KLINE_SOURCE_LIMIT = 750`。canonical 查询是 `ORDER BY date DESC LIMIT n`。`get_or_fetch` 的 mirror 查询没有 SQL `LIMIT`，返回前再按同一 `limit` 截断。只传 `limit` 时窗口还会扩到大约 `limit × 1.5 + 30` 个自然日，所以 250 行请求能扫到比 250 个交易日更早的日期。

   任一侧返回行数达到 `limit` 时，比较会把两侧都裁到较新的那个最旧日期。更早的行记在 `samples_json` 的 `cap_excluded`，不算缺口。`mirror_count` / `canonical_count` 仍是截断前拿到的行数，250 对 262 这种差还看得见。

   `day_ok` 只看对齐窗口里最新交易日：当日 mirror 有而 canonical 没有，或当日可比列不一致，记 `DIFF`。更早的缺行（`historical_missing`）和 `canonical_only`（旧 `mirror_a_daily` 空洞；2026-10-08 之后 mirror cron 按设计停写）写在 `samples_json` 第一条 `kind=judgment` 里，也记在 `canonical_only` 列，不把 `status` 打成 `DIFF`，不打断下面的 5 日。审计列 `missing_in_canonical` 和 `value_diff` 现在就是当日计数。

   ```sql
   -- 只读。时间列以 SHOW COLUMNS 为准。
   SELECT status,
          COUNT(*) AS n,
          SUM(missing_in_canonical) AS same_day_missing,
          SUM(value_diff) AS same_day_value_diffs,
          SUM(canonical_only) AS mirror_holes
   FROM shadow_read_audit
   WHERE source_key = 'a_daily'
     AND route_path = 'routes.stock.quote.daily'
     AND read_mode = 'shadow'
     AND created_at >= UTC_TIMESTAMP() - INTERVAL 10 DAY
   GROUP BY status;
   ```

   这 5 个开市日里，抽到的窗口应是 `PASS`：当日 `missing_in_canonical = 0` 且当日 `value_diff = 0`。`canonical_only > 0` 或 judgment 里的 `historical_missing > 0` 可以同时出现，不挡。有 `DIFF` 就不要打开。港股同一套判定，把 `source_key` 换成 `hk_daily`、`route_path` 换成 `routes.hk.quote.daily` 即可，不单独开开关。

   连续天数用 `data_mirror._read_gate.summarize_audits`：按 `window_end` 分组，从最新一天往回数，遇到当日 `DIFF` / `ERROR` / `INCOMPLETE`，或调用方传入的 `mirror_only > 0`，就停。`format_cutover_summary` 会把 `historical_missing` 和 `canonical_only` 打在摘要里，并写明它们不计入 streak。

3. 健康检查里的「A股日线」只说明上市个股最新日是否跟上日历。它不能代替上面的键差和列差。

## 怎么只开这一个接口

在 fin-data 进程环境（生产是 `/etc/fin-data-prod.env`）加一行，然后重启进程。仓库和 `.env.example` 里不要写成 `market`。

```
FIN_DATA_A_SHARE_QUOTE_DAILY_READ=market
```

同时确认这几项没有被改：

- `FIN_DATA_READ_SOURCE` 不设置，或仍是 `shadow`
- `FIN_DATA_A_SHARE_API_CANONICAL_SINK` 不设置（默认关）
- `a_eod_bundle` 仍是 `enabled=0`
- 15:10 / 16:40 / 22:10 incremental 与 21:00 mirror cron 仍在

重启后抽一只已对账通过的代码：

```bash
curl -sS "http://127.0.0.1:8000/api/v1/tushare/stock/quote/daily?ts_code=600519.SH&start_date=YYYYMMDD&end_date=YYYYMMDD&limit=5"
```

成功时 HTTP 200，体里 `_read_source` 为 `market`，`items` 仍是 Tushare 列名。再拿同一窗口的 mirror 行对一下 `close` / `vol`。

最新交易日 mirror 有、主表没有，应是 HTTP 503，`error` 为 `a_share_quote_daily_market_incomplete`，`reason` 含 `missing_in_canonical`。最新交易日可比列不一致同样 503，`reason` 含 `value_diff`。这条请求不会去打 Tushare，也不会写 mirror。`shadow_read_audit` 里对应行的 `read_mode=market`、`status=INCOMPLETE`。比较的是和 `get_or_fetch` 相同的规整窗口，不是返回给客户端的 `limit` 截断。窗口里更早的缺行和 `canonical_only` 不 503，审计记 `PASS`，计数在 judgment 里。

两边都没有行时返回 200 和空 `items`，状态记 `EMPTY`。这表示没有 mirror 键可对照，不是缺口补齐。本该有 K 线的代码若返回空，把开关拨回 `mirror`。

投影查询失败同样 503（`a_share_quote_daily_market_unavailable`），不回退上游。

## 回滚 quote/daily

只动 `FIN_DATA_A_SHARE_QUOTE_DAILY_READ`：删掉它，或改成 `mirror`，然后重启 fin-data。

回滚后，单代码窗口不再带 `_read_source=market`，重新走 mirror/shadow。不要为了回滚去停 15:10、16:40、22:10 或 21:00，也不要打开 `a_eod_bundle`。

## daily-basic 和 A 股复权因子

2026-10-24 起这两个接口的代码默认是 `market`。部署后不要在进程环境里预先写成 `market`，也不要为了“打开”去改 `FIN_DATA_READ_SOURCE`。重启之后，未设置时单代码窗口读主表投影，响应里 `_read_source=market`。最新交易日不完整是 503，不会悄悄打 Tushare。

回滚才写下面这种显式遗留值，然后重启 fin-data：

```
FIN_DATA_A_SHARE_DAILY_BASIC_READ=mirror
```

```
FIN_DATA_A_SHARE_ADJ_FACTOR_READ=mirror
```

打开之前的对账仍然有用，用来确认主表盖住 mirror 全日集合。键差脚本：

```bash
cd services/fin_data
python3 scripts/reconcile_a_share_daily_gap.py \
  --dates YYYYMMDD,YYYYMMDD,YYYYMMDD,YYYYMMDD,YYYYMMDD \
  --datasets a_daily_basic
```

复权因子把 `--datasets` 换成 `adj_factor`。业务列差看 `shadow_read_audit`：`source_key` 用 `a_daily_basic` 或 `adj_factor`，`route_path` 用 `routes.stock.daily_basic` 或 `routes.stock.quote.adj_factor`。判定与上面的 quote/daily 相同，只看最新交易日。

同时确认这些没有被改：

- `FIN_DATA_READ_SOURCE` 不设置，或仍是 `shadow`。不要设成 `canonical`。
- `FIN_DATA_A_SHARE_API_CANONICAL_SINK` 不设置（默认关）。
- `a_eod_bundle` 仍是 `enabled=0`。
- 15:10 / 16:40 / 22:10 incremental 与 21:00 mirror cron 仍在。
- `FIN_DATA_A_SHARE_RED_K_FILL_READ` 不设置。红 K 历史补洞还不读它。

重启后抽一只已对账通过的代码：

```bash
curl -sS "http://127.0.0.1:8000/api/v1/tushare/stock/daily-basic?ts_code=600519.SH&start_date=YYYYMMDD&end_date=YYYYMMDD&limit=5"
curl -sS "http://127.0.0.1:8000/api/v1/tushare/stock/quote/adj-factor?ts_code=600519.SH&start_date=YYYYMMDD&end_date=YYYYMMDD&limit=5"
```

成功时 HTTP 200，体里 `_read_source` 为 `market`。最新交易日 mirror 有、投影没有，或当日可比列不一致，应是 HTTP 503，`error` 为 `a_share_daily_basic_market_incomplete` 或 `a_share_adj_factor_market_incomplete`。这条请求不会去打 Tushare，也不会写库。两边都没有行时返回 200 和空 `items`。

`GET /api/v1/mirror/stats` 里对应项的 `mode` 应为 `market`，`wired` 为 `true`。

### 回滚这两个接口

把要退回的那一个变量写成 `mirror`（或 `shadow` / `off`），然后重启 fin-data。删掉变量会回到代码默认 `market`，不是回到旧的 mirror 读。另一个接口不要一起动。不要为了回滚去改 `FIN_DATA_READ_SOURCE`、打开 `FIN_DATA_A_SHARE_API_CANONICAL_SINK`、打开 `a_eod_bundle`，也不要停 15:10、16:40、22:10 或 21:00。

## 还没接的读者

红 K 历史补洞仍不读 `FIN_DATA_A_SHARE_RED_K_FILL_READ`。`crawl/crawl_kline_stats.py` 的 `_fetch_mirror_daily` 继续走 `read_local_rows`。15:30 东财快照不动。cache miss 改成只入队 repair、连 mirror 也不写，仍不是这一步。
