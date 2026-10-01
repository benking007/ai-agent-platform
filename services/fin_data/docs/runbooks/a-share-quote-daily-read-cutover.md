# A 股 quote/daily 读切换（ADR 0006 Phase 3 第一步）

这一步只给一个接口加开关。默认关闭，对外仍读 mirror。双写还在：15:10、16:40、22:10 的 incremental，以及 21:00 的 mirror 刷新，都不要停。不要把 `a_eod_bundle.enabled` 改成 1。不要设置 `FIN_DATA_READ_SOURCE=canonical`。

云端变更不连生产库。下面的核对用只读账号；打开开关是运维在生产进程环境里做的事，不在仓库配置里做。

## 开关

| 变量 | 谁读 | 默认 |
| --- | --- | --- |
| `FIN_DATA_A_SHARE_QUOTE_DAILY_READ` | `GET /api/v1/tushare/stock/quote/daily` 的单 `ts_code` 窗口 | 不设置 = `mirror` |
| `FIN_DATA_A_SHARE_DAILY_BASIC_READ` | 还不读 | 设了也没有效果 |
| `FIN_DATA_A_SHARE_ADJ_FACTOR_READ` | 还不读 | 设了也没有效果 |
| `FIN_DATA_A_SHARE_RED_K_FILL_READ` | 还不读 | 设了也没有效果 |

`quote/daily` 认这些值：

- 不设置、空、`mirror`、`shadow`、`off`：现有 `get_or_fetch`。返回 mirror 行，shadow 照旧并行探测。缺口仍会补 mirror。A 股这条默认不写主表（`FIN_DATA_A_SHARE_API_CANONICAL_SINK` 保持关闭）。
- `market`：读 `a_daily` 的 canonical 投影，也就是 `market_daily_kline` 经 `core_instruments` 投影成 Tushare 列。不调用 `get_or_fetch`，不写 mirror，不写主表。
- 其他值，包括 `canonical`：这个接口的单代码窗口返回 503 `invalid_a_share_quote_daily_read_flag`。`canonical` 只属于进程级 `FIN_DATA_READ_SOURCE`，不能拿来切这一个接口。

只传 `trade_date`、或 `ts_code` 里带逗号的请求不看这个开关，仍打上游。

`GET /api/v1/mirror/stats` 的 `a_share_route_reads.stock_quote_daily.mode` 能看到进程里的解析结果。保留名的 `wired` 是 `false`。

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

2. 业务列。请求路径上的 shadow 审计和运行时用的是同一套比较（OHLCV、`pre_close`、`change`、`pct_chg`、`vol`、`amount`）：

   ```sql
   -- 只读。时间列以 SHOW COLUMNS 为准。
   SELECT status,
          COUNT(*) AS n,
          SUM(missing_in_canonical) AS missing_keys,
          SUM(value_diff) AS value_diffs
   FROM shadow_read_audit
   WHERE source_key = 'a_daily'
     AND route_path = 'routes.stock.quote.daily'
     AND read_mode = 'shadow'
     AND created_at >= UTC_TIMESTAMP() - INTERVAL 10 DAY
   GROUP BY status;
   ```

   这 5 个开市日里，抽到的窗口应是 `PASS`：`missing_in_canonical = 0` 且 `value_diff = 0`。有 `DIFF` 就不要打开。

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

已知 mirror 有、主表没有的窗口应是 HTTP 503，`error` 为 `a_share_quote_daily_market_incomplete`。可比列不一致同样 503，`reason` 含 `value_diff`。这条请求不会去打 Tushare，也不会写 mirror。`shadow_read_audit` 里对应行的 `read_mode=market`、`status=INCOMPLETE`。比较的是和 `get_or_fetch` 相同的规整窗口，不是 `limit` 截断后的那几行；只传 `limit` 时窗口会扩到大约 `limit × 1.5 + 30` 天，这段里的历史缺口也会 503。

两边都没有行时返回 200 和空 `items`，状态记 `EMPTY`。这表示没有 mirror 键可对照，不是缺口补齐。本该有 K 线的代码若返回空，把开关拨回 `mirror`。

投影查询失败同样 503（`a_share_quote_daily_market_unavailable`），不回退上游。

## 回滚

只动这一个变量：删掉它，或改成 `mirror`，然后重启 fin-data。

回滚后，单代码窗口不再带 `_read_source=market`，重新走 mirror/shadow。不要为了回滚去停 15:10、16:40、22:10 或 21:00，也不要打开 `a_eod_bundle`。

## 后面三个读者怎么接

现在不要设那三个保留变量。接线时沿用同一个模式：默认不读主表；显式 `market` 才读该数据集的投影；mirror 键缺失或可比列不一致就 503，不回退上游，不写库。仍不要动 `FIN_DATA_READ_SOURCE`。

| 顺序 | 变量 | 投影 | 代码位置 |
| --- | --- | --- | --- |
| daily-basic | `FIN_DATA_A_SHARE_DAILY_BASIC_READ` | `market_daily_basic` | `routes/tushare_stock_aux_routes.py` 的 `stock_daily_basic` |
| A 股复权因子 | `FIN_DATA_A_SHARE_ADJ_FACTOR_READ` | `market_adj_factor` 的 A 股个股行 | `routes/tushare_stock_routes.py` 的 `stock_quote_adj_factor`。HK/US 读者保持原路径 |
| 红 K 历史补洞 | `FIN_DATA_A_SHARE_RED_K_FILL_READ` | 主表个股日线 | `crawl/crawl_kline_stats.py` 的 `_fetch_mirror_daily`。15:30 东财快照不动 |

daily-basic 和复权因子要等 quote/daily 已经在 `market` 上稳定，并且各自数据集也有连续 5 个开市日 `mirror_only=0`、业务列差为 0。红 K 补洞更靠后。cache miss 改成只入队 repair、连 mirror 也不写，仍不是这一步。
