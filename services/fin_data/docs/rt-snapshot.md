# Tushare 实时行情最新快照

## 语义与表结构

本模块保存“最近一次完整拉取”的扁平快照，不保存历史。四张表均以
`ts_code` 为主键；同一轮所有行共享 `snapshot_id`、`session_date`、
`as_of`、`fetched_at`，并对 `fetched_at` 建索引。

| 接口 | 表 | 接口字段 |
| --- | --- | --- |
| `rt_k` | `rt_a_kline_snapshot` | `ts_code/name/pre_close/high/open/low/close/vol/amount/num` |
| `rt_hk_k` | `rt_hk_kline_snapshot` | `ts_code/pre_close/close/high/open/low/vol/amount` |
| `rt_etf_sz_iopv` | `rt_etf_iopv_snapshot` | `trade_time/ts_code/vol/num/amount/price/iopv/pre_iopv/buy_num/buy_vol/sell_num/sell_vol` |
| `rt_sw_k` | `rt_sw_kline_snapshot` | `ts_code/name/trade_time/close/pre_close/high/open/low/vol/amount/pct_change` |

写入不是逐行长期 upsert。`sync/rt_snapshot.py` 在一个事务中先 upsert 本轮
所有行，再删除 `snapshot_id` 不等于本轮的旧行；空的成功结果会清空该类表。
事务失败会 rollback，读者只能看到旧的完整快照或新的完整快照，不会看到
提交后的混合轮次。

DDL 位于 `docs/rt_snapshot_ddl.sql`，应用启动不会自动建表，本轮也不执行它。

## 交易时段与调度

所有时间按 `Asia/Shanghai`（UTC+8）：

- A 股、深市 ETF IOPV、申万：周一至周五
  `09:30-11:30`、`13:00-15:00`，共享 60 秒循环任务。
- 港股：周一至周五 `09:30-12:00`、`13:00-16:00`，独立 5 秒循环任务。
- 时钟窗口之外直接跳过，不请求交易日历或实时接口。
- A 股交易日读取生产已有的 `core_trade_calendar`（`SH/SZ`）。港股本地没有
  `hk_tradecal` 表，常驻进程每天首次进入时钟窗口时通过 Tushare
  `hk_tradecal` 查询一次并缓存。日历缺失或失败时 fail closed，60 秒后重试，
  不冒险在未知休市日轮询行情。

只读盘点显示：root cron 适合分钟级但不能表达稳定的 5 秒节拍；应用内
`jobs/job_worker.py` 是持久任务队列，也不是固定高频 scheduler。因此采用两个
独立 systemd 常驻 service：

- `fin-data-rt-hk-snapshot.service`：`loop --kind rt_hk_k --interval 5`
- `fin-data-rt-snapshot-minute.service`：`loop --kind minute --interval 60`

unit 模板在 `install/systemd/`。安装脚本必须显式传 `--enable-now`，避免误执行：

```bash
cd /root/workspace/ai-agent-platform/services/fin_data
sudo ./install/install_rt_snapshot_systemd.sh --enable-now
```

## 频控与失败处理

所有实时接口和 `hk_tradecal` 都先经过
`jobs/tushare_global_limiter.shared_tushare_limiter()`，并用 `ttl=0` 绕过行情
缓存。正常理论负载为港股约 12 次/分钟，加三个低频接口各 1 次/分钟。

识别到 HTTP 429、Tushare 频率/限流提示或 `Too Many Requests` 时，调用共享
limiter 的 `on_rate_limit()`，记录降档、退避秒数和接口名；默认退避后只重试
一次。共享状态会让当前 P0/P1 后台任务和两个快照进程共同降速。单接口失败
不会阻止同一分钟组里的另外两个接口刷新。

## 手动运行

命令必须在 fin-data 工作目录执行。非 dry-run 写库入口会调用
`require_mysql_production()`，未注入明确的生产环境时会拒绝运行。

```bash
cd /root/workspace/ai-agent-platform/services/fin_data

# 仅在交易时段拉取/映射，不写库
.venv/bin/python3 -m sync.rt_snapshot once --kind rt_k --dry-run
.venv/bin/python3 -m sync.rt_snapshot once --kind rt_hk_k --dry-run
.venv/bin/python3 -m sync.rt_snapshot once --kind rt_etf_sz_iopv --dry-run
.venv/bin/python3 -m sync.rt_snapshot once --kind rt_sw_k --dry-run

# 联调时忽略交易时段；仍不写库
.venv/bin/python3 -m sync.rt_snapshot once --kind minute --dry-run --force

# 受控的 12 轮、5 秒间隔港股频控探针
.venv/bin/python3 -m sync.rt_snapshot loop --kind rt_hk_k \
  --interval 5 --max-rounds 12 --dry-run --force

# 建表及注入生产环境后，手工覆盖刷新一轮
set -a
. /root/workspace/ai-agent-platform/services/fin_data/.env
. /etc/fin-data-prod.env
set +a
.venv/bin/python3 -m sync.rt_snapshot once --kind rt_hk_k --force
```

## 建表、启停与观测

验收后由父代理执行 DDL：

```bash
cd /root/workspace/ai-agent-platform/services/fin_data
set -a
. /etc/fin-data-prod.env
set +a
MYSQL_PWD="$DB_PASSWORD" mysql \
  --host="$DB_HOST" --port="$DB_PORT" --user="$DB_USER" \
  --database="$DB_NAME" < docs/rt_snapshot_ddl.sql
```

DDL 成功后才能安装/启用服务。常用运维命令：

```bash
systemctl status fin-data-rt-hk-snapshot.service \
  fin-data-rt-snapshot-minute.service
journalctl -u fin-data-rt-hk-snapshot.service -n 100 --no-pager
journalctl -u fin-data-rt-snapshot-minute.service -n 100 --no-pager
systemctl stop fin-data-rt-hk-snapshot.service \
  fin-data-rt-snapshot-minute.service
systemctl start fin-data-rt-hk-snapshot.service \
  fin-data-rt-snapshot-minute.service
```

检查四类最新轮次与行数：

```sql
SELECT 'rt_a_kline_snapshot' AS tbl, COUNT(*) AS rows_n,
       COUNT(DISTINCT snapshot_id) AS rounds, MAX(fetched_at) AS fetched_at
FROM rt_a_kline_snapshot
UNION ALL
SELECT 'rt_hk_kline_snapshot', COUNT(*), COUNT(DISTINCT snapshot_id), MAX(fetched_at)
FROM rt_hk_kline_snapshot
UNION ALL
SELECT 'rt_etf_iopv_snapshot', COUNT(*), COUNT(DISTINCT snapshot_id), MAX(fetched_at)
FROM rt_etf_iopv_snapshot
UNION ALL
SELECT 'rt_sw_kline_snapshot', COUNT(*), COUNT(DISTINCT snapshot_id), MAX(fetched_at)
FROM rt_sw_kline_snapshot;
```

健康状态应满足非空表的 `rounds=1`。收盘后服务继续存活但不请求行情，表保留
当天最后一轮快照。
