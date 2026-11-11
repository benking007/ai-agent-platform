# 采集任务收敛部署手册（2026-11-10）

本次部署把 [采集任务体系复盘](./collection-task-architecture-review-20261110.md) 第 8 节的决定（D1–D9）落到生产。代码在 `cursor/collection-phase0-e705` 分支，已包含 [PR #302](https://github.com/benking007/ai-agent-platform/pull/302)、[PR #303](https://github.com/benking007/ai-agent-platform/pull/303)、[PR #304](https://github.com/benking007/ai-agent-platform/pull/304) 的提交，三者不必单独部署。

时间一律是北京时间。所有命令默认在 fin-data 主机上以 root 执行。

## 0. 一页看懂

| 改了什么 | 生产上要做什么 | 出问题怎么退 |
|---|---|---|
| 开放平台产品只由独立采集服务调度（D1），81 条 APScheduler 内置任务停用 | `apply_task_decisions.py --phase disable` | `--phase rollback --record <disable 记录>` |
| 主数据、日度事件改由同步定义调度（D4），7 条内置任务换成 `event_*` | `--phase disable` 之后 `--phase activate`，再重启 fin-data | 先回滚 activate 记录，再回滚 disable 记录，重启 |
| A 股日线三件套只留盘后增量（D5），21:00 镜像刷新去掉 A 股部分 | 验收期内设 `FIN_DATA_MIRROR_CRON_SOURCES` 保留旧行为，10 个交易日 PASS 后删掉 | 重新设回这个变量，重启 |
| 公告只留 ASPD（D5），`tushare_announcements_daily` 停用 | 随 `--phase disable` 完成 | 同 disable 回滚 |
| 策略 / Agent 任务迁出 `cron_tasks`，改由系统 crontab 跑 | 装 `cron/strategy_crontab.txt`，再 `--phase cleanup --include-migrated` | 恢复旧 crontab；`cron_tasks` 行要从备份恢复 |
| XTick 和已删命令的 `cron_tasks` 行删除 | 随 `--phase cleanup` 完成 | 从备份恢复 |
| 开放平台读侧不再按批次过期（D7） | 重启 fin-data 和 `:8002 open_service` | 回退代码 |
| `mkt_*` 快照批量写入（#303），主表数据集只发布水位（D8 第一步） | 重启 `financial-collection.service` | 回退代码 |
| Tushare 限流状态文件移出 `/tmp`，每次调用都过限流 | 两个服务指向同一文件，预建锁文件 | 删掉变量即回到代码默认路径 |
| cron 退出码 75 / 78 记 `partial` / `skipped_config`，健康看板按失败计 | 无 | 回退代码 |
| 数据永久保留（D9）：行情快照清理只删被覆盖的旧版本（[PR #306](https://github.com/benking007/ai-agent-platform/pull/306)），滚动快讯旧批次按天归档，实时类被替换的整代压缩归档，采集服务不再删审计 | 重启 fin-data、`:8002 open_service` 和 `financial-collection.service`（第 4.5 节已包含）；`open_text_news_archive`、`open_realtime_archive` 首次发布时自动建 | 回退代码；归档表留着不影响旧代码 |
| 表不再按天数删除（D9）：`cleanup_config.json` 清空（含 `cron_logs`），`kaipanla_cleanup`、`compat_diagnostics_prune` 停用 | `cleanup_tables` 下次运行即什么都不删；两条内置任务随 `--phase disable` 停用 | 恢复配置；同 disable 回滚 |

## 1. 部署窗口

整套部署要重启 fin-data 两次、采集服务一次。重启会杀掉正在跑的 cron 子进程。

建议放在周六白天。周末 A 股、港股都不开盘，盘后增量和 21:00 刷新不跑，`--phase activate` 也不会因为内置任务在跑而被拒。第一个交易日（周一）盘后做第 9 节的核验。

如果只能放在工作日，避开 15:00–23:30（盘后增量、镜像刷新、财报、公告、质量巡检集中在这段），也避开 08:00–08:30（`hsgt_daily` 08:20）。

## 2. 前置检查

### 2.1 采集服务必须健康

D1 停用的 81 条内置任务，此后只有 `financial-collection.service` 在刷新。它不健康时不要执行 `--phase disable`，否则这些产品会停更。

```bash
systemctl status financial-collection.service --no-pager
python3 - <<'EOF'
import json, collections
snap = json.load(open('/var/lib/financial-data/collection-status.json'))
jobs = snap.get('jobs', {})
print('generated_at', snap.get('generated_at'), 'jobs', len(jobs))
print(collections.Counter(j.get('status') for j in jobs.values()))
EOF
```

`generated_at` 应在几秒之内（采集服务每秒导出一次）。大部分作业应是 `ready`；成片 `not_ready` 先查采集服务日志 `journalctl -u financial-collection.service`，不要继续。

### 2.2 两份检出

fin-data 主服务和系统 crontab 用 `/root/workspace/ai-agent-platform`，采集服务的 unit 写的是 `/opt/ai-platform`。如果这是两份检出，第 4 节的拉代码两边都要做，并且停在同一提交。下文用两个变量：

```bash
export FIN_DATA_DIR=/root/workspace/ai-agent-platform/services/fin_data
export COLLECTOR_ROOT=/opt/ai-platform
```

### 2.3 进入 fin-data 环境的方法

下文所有 `python` 命令都按 fin-data 进程同样的方式加载环境（`.env`，再用 `/etc/fin-data-prod.env` 覆盖 DB 键）：

```bash
cd "$FIN_DATA_DIR"
set -a; . ./.env; [ -f /etc/fin-data-prod.env ] && . /etc/fin-data-prod.env; set +a
```

### 2.4 备份

`--phase cleanup` 删行，不可用记录回滚，必须先备份。另两张表也一起备份，便于对照。

```bash
STAMP=$(date +%Y%m%dT%H%M%S)
mysqldump -h "$DB_HOST" -P "${DB_PORT:-3306}" -u"$DB_USER" -p"$DB_PASSWORD" \
  --single-transaction --no-create-info "$DB_NAME" \
  cron_tasks ops_sync_definitions > /root/backup/fin-data-tasks-$STAMP.sql
crontab -l > /root/backup/crontab-$STAMP.txt
```

`cron_logs` 很大，不必整表备份；cleanup 只删被删任务的日志。

### 2.5 留存部署前的生产状态

```bash
.venv/bin/python scripts/export_task_checklist.py --from-db \
  --csv /root/backup/task-checklist-before-$STAMP.csv \
  --markdown /root/backup/task-checklist-before-$STAMP.md
```

## 3. Tushare 限流状态文件

两个进程必须共用同一个状态文件，额度才是全局的。`financial-collection.service` 有 `PrivateTmp=true`，看到的 `/tmp` 和 fin-data 不同，所以文件不能放 `/tmp`。

fin-data 以 root 运行，采集服务以 `fin-data` 用户运行。锁文件若被 root 先建出来（0644），采集服务就打不开，所以要预建锁文件并交给 `fin-data` 用户：

```bash
ls -ld /var/lib/financial-data      # 已存在，属主 fin-data；不要为此改目录权限
install -o fin-data -g fin-data -m 0660 /dev/null /var/lib/financial-data/tushare-global-rate.json.lock
```

状态文件本身是原子替换的（写临时文件再改名），只要两边对目录有写权限即可，不必预建。

两个服务都加同一行（采集服务的 `/etc/financial-data/collection.env` 多半已经有，核对即可）：

```dotenv
FIN_DATA_TUSHARE_LIMITER_STATE=/var/lib/financial-data/tushare-global-rate.json
FIN_DATA_TUSHARE_GLOBAL_RATE_PER_MIN=100
```

fin-data 写在 `$FIN_DATA_DIR/.env` 或 `/etc/fin-data-prod.env`。

注意：以前 fin-data 没设这个变量时，离线调用不经过限流；这次之后每次调用都过限流。速率按两个进程合计计算，默认每分钟 100 次。重启后如果 fin-data 的 Tushare 任务明显变慢，那是限流在生效，不是故障；需要调速率时两边一起改。

## 4. 拉代码、改环境、第一次重启

### 4.1 拉代码，不重启

```bash
cd /root/workspace/ai-agent-platform && git fetch origin && git checkout <合并后的 main 或本分支的提交>
# 如果 /opt/ai-platform 是另一份检出，同样切到这一提交
```

### 4.2 看计划

```bash
cd "$FIN_DATA_DIR"   # 并按 2.3 加载环境
.venv/bin/python scripts/apply_task_decisions.py > /root/backup/task-decisions-plan-$STAMP.json
```

不带参数只打印计划，不写库。输出的几段：

| 段 | 内容 | 看什么 |
|---|---|---|
| `disable.cron_tasks` | 将被置 `enabled=0` 的行，带原因（D1 / D4 / D5 / D9） | 生产当前启用的 D1、D4、D5、D9 任务应当都在；数量应接近 91，减去生产早已停用的 |
| `disable.retire_definitions` | 将改回 `registered + enabled=0` 的同步定义 | 通常只有 `a_eod_bundle`（生产是 `active + enabled=0`） |
| `activate` | D4 的 7 条定义，带 `blocker` | 这一步看时都会有 blocker（内置任务还开着），正常 |
| `cleanup.removed` | XTick 等命令已删除的行 | 将被删除 |
| `cleanup.migrated` | 迁到策略 crontab 的 8 条，带生产钟点和换算后的 vixie 写法 | 用来改 4.4 的策略 crontab |
| `unknown_source_rows` | 代码里不认识的 `source_id` | 应为空；不为空先查清来历，本手册不处理 |

这一步是在新代码、旧库上看的：`event_hsgt` 在库里还是 v1，重启之后 seed 会补上 v2。activate 之前要重新看一次计划（第 6 节）。

### 4.3 环境变量

在 fin-data 的环境文件里加：

```dotenv
# D5 验收期内保留 21:00 镜像刷新里的 A 股三源；第 8 节验收通过后删掉这一行
FIN_DATA_MIRROR_CRON_SOURCES=a_daily,a_daily_basic,adj_factor,hk_daily,sw_sector_daily
```

为什么要留：ADR 0006 的验收是逐日比较 `mirror_a_*` 与主表的键集，mirror 停写就没法比。验收之前，盘后增量写主表，21:00 刷新继续写 mirror 并经 canonical sink 写主表，与部署前一样。

其他新变量都有默认值，一般不用设：

| 变量 | 默认 | 用途 |
|---|---|---|
| `FIN_DATA_CRON_REALTIME_WORKERS` / `_BULK_WORKERS` / `_DEFAULT_WORKERS` | 6 / 3 / 8 | APScheduler 三个执行器的线程数 |
| `FIN_DATA_CRON_LOCK_DIR` | `$FIN_DATA_DIR/data/cron-locks` | 同一 `source_id` 互斥锁 |
| `FIN_DATA_STRATEGY_LOCK_DIR` | `$FIN_DATA_DIR/data/locks` | 策略任务互斥锁 |
| `FIN_DATA_TASK_DECISIONS_DIR` | `$FIN_DATA_DIR/data/task-decisions` | `apply_task_decisions.py` 的执行记录 |

### 4.4 改好策略 crontab

`cron/strategy_crontab.txt` 里 5 条钟点已写好。3 条模拟盘（`paper_trade_*`）的钟点只在生产 `cron_tasks` 里，文件里是注释掉的占位。按 4.2 计划里 `cleanup.migrated` 的这三行处理：

- 生产 `enabled=1` 的：用它的 `vixie_expr` 替换占位钟点，去掉行首 `#`。
- 生产 `enabled=0` 的：保持注释。

星期口径不同，不能照抄：APScheduler 的 `0-4` 是周一至周五，vixie cron 的 `1-5` 才是周一至周五。生产行若写的是 `1-5`，实际是周二至周六，换算后是 `2-6`。`vixie_expr` 已经换算好。

另外 5 条若生产钟点与文件不同（`schedule_matches=false`），以生产为准改文件，或者确认改用文件里的钟点。

在主机上改（不提交到仓库也可以，但下次拉代码会冲突；建议把改好的文件提交回来）。

### 4.5 第一次重启

```bash
systemctl restart fin-data
# :8002 open_service 用它现有的方式重启（D7 读侧改动在 open_products 里，它也加载）
systemctl restart financial-collection.service
journalctl -u fin-data -n 200 --no-pager | grep -E "active_sync_definitions=|Scheduler started|ERROR"
```

重启后：

- seed 补上 `event_hsgt@2`（08:20），v1 置 `is_current=0`。seed 不改任何行的 `enabled` 和 `activation_state`。
- 被删命令的 `cron_tasks` 行（策略、XTick）到点会报「没有命令」。所以 4.6 要紧跟着做。
- D1 / D4 / D5 的内置任务这时仍是启用的，和部署前一样在跑。

### 4.6 装 crontab、清理迁出的行

系统 crontab 是三份文件拼起来的整体。只装 `fin_data_crontab.txt` 会把 iFund 的 4 行丢掉。

```bash
cd "$FIN_DATA_DIR"
cat cron/fin_data_crontab.txt cron/strategy_crontab.txt cron/external/ifund_crontab.txt > /root/backup/crontab-new-$STAMP.txt
diff <(crontab -l) /root/backup/crontab-new-$STAMP.txt   # 逐条核对
crontab /root/backup/crontab-new-$STAMP.txt
```

核对要点：

- 旧 crontab 里如果还有已经改由 APScheduler 或采集服务调度的命令（`fin_data_crontab.txt` 头部列了清单），新 crontab 里没有它们是对的。
- 旧 crontab 里有、三份文件里都没有的行（别的服务的任务），手工补进新文件再装。
- 三份文件的 `ENV_FILE` / `FIN_DATA_DIR` 路径要和主机一致。Debian / Ubuntu 的 cron 不认 `CRON_TZ`，主机时区必须是 `Asia/Shanghai`（`timedatectl`）。

装好之后清理：

```bash
.venv/bin/python scripts/apply_task_decisions.py --apply --phase cleanup --include-migrated
```

输出里 `deleted_cron_tasks` 是删掉的行，`kept_blocked` 是没删的迁出行：生产启用、但策略 crontab 里还是注释的。有 `kept_blocked` 时退出码是 3，回到 4.4 把对应行装上，再跑一次。

## 5. 停用内置任务（D1、D4、D5、D9）

再确认一次 2.1，然后：

```bash
.venv/bin/python scripts/apply_task_decisions.py --apply --phase disable
```

输出里的 `record` 是这次的执行记录（`data/task-decisions/disable-<时间>.json`），保存了每一行停用前的值。**把路径记下来，回滚要用。**

这一步不用重启：调度器到点会读库，发现行已停用就跳过并注销这条任务。已经在跑的实例跑完为止，不会被打断。

停完之后马上核对（第 9.1 节第一条 SQL）。

## 6. 激活同步定义（D4）

等 5 停用的内置任务里没有在跑的实例（D4 那 7 条都在 08:20、16:10–17:45 之间，周末不跑）。先看计划：

```bash
.venv/bin/python scripts/apply_task_decisions.py | python3 -c "import json,sys; [print(d['definition_key'], d['version'], d['blocker']) for d in json.load(sys.stdin)['activate']]"
```

7 条都应是 `blocker=None`，`event_hsgt` 应是版本 2。有 blocker 的会写明原因：

- `builtin ... still enabled`：第 5 节没生效，查是不是有人把行又打开了。
- `source lock held` / `running cron_logs [...]`：还有实例在跑，等它跑完再来。`running` 日志若是重启前被杀掉的残留（`started_at` 在 3 小时内、进程已不在），把那条日志改成 `abandoned`（与清扫任务同一状态）再来：

```sql
UPDATE cron_logs SET status = 'abandoned', finished_at = <当前时间>, error_msg = 'abandoned: killed by restart'
WHERE id IN (<blocker 里列出的 id>) AND status = 'running';
```

然后：

```bash
.venv/bin/python scripts/apply_task_decisions.py --apply --phase activate
systemctl restart fin-data
journalctl -u fin-data -n 200 --no-pager | grep "active_sync_definitions="
```

同步定义只在启动时注册，所以这里必须重启。`active_sync_definitions=` 里应出现 `event_a_stock_basic`、`event_hk_basic`、`event_etf`、`event_fina`、`event_hsgt`、`event_block_trade`、`event_rate`，以及原来就有的 `event_us_basic`、`event_us_etf`、`event_hk_etf_index`、`ops_incremental_daily_*` 等。

同样记下输出里的 `record` 路径。退出码 3 表示有定义被拒，按上面的原因处理后再跑一次，再重启一次。

钟点（与原内置任务相同）：

| 定义 | 钟点 | 原内置任务 |
|---|---|---|
| `event_hsgt@2` | 工作日 08:20 | `hsgt_daily` |
| `event_a_stock_basic@1` | 工作日 16:10 | `a_stock_basic` |
| `event_hk_basic@1` | 每天 16:20 | `hk_basic` |
| `event_etf@1` | 工作日 16:35 | `etf_daily` |
| `event_fina@1` | 工作日 17:25 | `fina_event_daily` |
| `event_block_trade@1` | 工作日 17:40 | `block_trade_daily` |
| `event_rate@1` | 工作日 17:45 | `rate_daily` |

## 7. 当天收尾

- 第 9.1 节的 SQL 全部跑一遍，结果存档。
- `python scripts/check_task_inventory.py --fail-on-overlap` 在仓库里应报 0 / 0（CI 也在跑）。
- 用 `export_task_checklist.py --from-db` 再导一份清单，和 2.5 的对比。

## 8. D5 验收：去掉 21:00 刷新里的 A 股部分

部署后连续 10 个交易日，每天盘后（22:30 之后）跑：

```bash
.venv/bin/python scripts/reconcile_a_share_daily_gap.py --dates <当日 YYYYMMDD> --datasets a_daily,a_daily_basic,adj_factor
```

通过线沿用 ADR 0006：每个数据集 `mirror_only=0`。同时看盘后增量三档（15:10 / 16:40 / 22:10）在 `ops_jobs` 里不是 failed，或 failed 只因 `partial_fail`（未映射代码）且 16:40 之后已补上。

10 天全部通过后：

1. 从 fin-data 环境文件删掉 `FIN_DATA_MIRROR_CRON_SOURCES`。
2. 重启 fin-data。
3. 次日确认 21:00 刷新的日志只有 `hk_daily`、`sw_sector_daily`，盘后增量照常。

某天不通过：不要删变量，按 ADR 0006 第 3.3.1、3.3.2 节查（`reconcile_a_share_daily_gap.py --apply`、`repair_a_share_audit_gaps.py`），重新从第 1 天计数。

删掉变量之后，`mirror_a_daily` / `mirror_a_daily_basic` 不再更新，`mirror_adj_factor` 里的 A 股行也不再更新。读路径不受影响：`quote/daily` 生产已设 `market`，`daily-basic`、`adj-factor` 代码默认 `market`。仍显式设成 `mirror` 的进程会读到停更的数据，部署前确认没有。

`a_eod_bundle` 和 `a_daily@1` / `a_daily_basic@1` / `adj_factor@1` / `conditional_repair@1` 保持 `registered + enabled=0`，不要打开。

## 9. 核验

### 9.1 当天

```sql
-- 1. 停用结果：D1 / D4 / D5 / D9 的内置任务都应是 0
SELECT enabled, COUNT(*) FROM cron_tasks
WHERE source_id LIKE 'supp\_%' OR source_id LIKE 'mkt\_%'
   OR source_id IN ('rt_a_stock_feed','rt_index_feed','rt_industry_feed','rt_stock_moneyflow','rt_sz_etf_iopv',
                    'eod_daily_screens','eod_cb_and_tail_daily','gov_margin_targets_esg','text_news_rolling',
                    'macro_economy_curves','a_stock_basic','hk_basic','etf_daily','fina_event_daily','hsgt_daily',
                    'block_trade_daily','rate_daily','tushare_announcements_daily','kaipanla_cleanup',
                    'compat_diagnostics_prune')
GROUP BY enabled;

-- 2. 迁出和删除的行应已不存在
SELECT id, source_id, enabled FROM cron_tasks
WHERE source_id LIKE 'xtick\_%'
   OR source_id IN ('red_k_pick','stock_tracker_leader_pick','industry_leaders_daily','industry_leaders_weekly',
                    'paper_trade_daily_sell','paper_trade_weekly_buy','paper_trade_weekly_snapshot',
                    'reversal_pick_v2','stock_tracker_portfolio_view','stock_tracker_morning_brief');

-- 3. 同步定义状态
SELECT definition_key, version, cron_expr, activation_state, enabled
FROM ops_sync_definitions
WHERE is_current = 1
  AND (definition_key LIKE 'event\_%' OR definition_key IN ('a_eod_bundle','a_daily','a_daily_basic','adj_factor','conditional_repair'))
ORDER BY definition_key;
-- 期望：10 条 event_* 都是 active / 1；后 5 条是 registered / 0

-- 4. 仍在 APScheduler 上的启用任务：与 2.5 导出的清单对照，应只剩清单里「保留」的那些
SELECT source_id, cron_expr FROM cron_tasks WHERE enabled = 1 ORDER BY source_id;
```

```bash
crontab -l | grep -c run_strategy_job.py          # 5，加上启用的模拟盘条数
crontab -l | grep -c /root/workspace/ifund        # 4
ls -l /var/lib/financial-data/tushare-global-rate.json*   # 两个文件都在，锁文件属主 fin-data
```

### 9.2 第一个交易日

```sql
-- 时间列都是北京时间的 ISO 字符串，按字符串比较；不要用 CURDATE()（库的时区可能是 UTC）
SET @d = '<当日 YYYY-MM-DD>';

-- 1. D4 定义当天都跑过且成功（以 ops_sync_runs 为准）
SELECT definition_key, status, started_at, finished_at
FROM ops_sync_runs
WHERE started_at >= @d
  AND definition_key IN ('event_hsgt','event_a_stock_basic','event_hk_basic','event_etf','event_fina','event_block_trade','event_rate')
ORDER BY started_at;

-- 2. 对应表当天有写入
SELECT MAX(cached_at) FROM a_stock_basic;
SELECT MAX(cached_at) FROM hk_basic;
SELECT MAX(trade_date) FROM etf_daily;
SELECT MAX(trade_date) FROM flow_hsgt_flow;
SELECT MAX(trade_date) FROM flow_block_trade;

-- 3. 停用的内置任务当天没有新日志
SELECT t.source_id, COUNT(*) FROM cron_logs l JOIN cron_tasks t ON t.id = l.task_id
WHERE l.started_at >= @d AND t.enabled = 0
GROUP BY t.source_id;
-- 期望：空

-- 4. 新的 partial / skipped_config 状态（以前这些都记成 success）
SELECT t.source_id, l.status, COUNT(*) FROM cron_logs l JOIN cron_tasks t ON t.id = l.task_id
WHERE l.started_at >= @d AND l.status IN ('partial','skipped_config','failed')
GROUP BY t.source_id, l.status;

-- 5. 开放平台行情水位：主表数据集当天有新快照
SELECT dataset, MAX(end_date), MAX(captured_at) FROM open_market_snapshot
WHERE dataset IN ('a_daily','a_daily_basic','a_factor','hk_daily','industry_daily')
GROUP BY dataset;
```

表名、列名以生产 `SHOW COLUMNS` 为准（例如 `ops_sync_runs` 的时间列）。

还要看：

- 公告：`text_announcement` 当天只有 ASPD（19:00）的新行，没有 17:30 那一批。
- 策略任务：`logs/strategy_jobs.log` 里每条任务一行 JSON 状态；同名任务重入时是 `skipped`。
- 健康看板：`partial` 和 `skipped_config` 现在按失败计，部署后可能多出几条降级。这是以前被当成成功的问题露出来了，逐条看是缺配置还是真失败，不要回退这项改动。
- 采集服务：`collection-status.json` 里开放平台产品照常 `ready`。`mkt_*` 的 5 个主表数据集（`a_daily`、`a_daily_basic`、`a_factor`、`hk_daily`、`industry_daily`）在主表写入者写到最近交易日之前，作业会报「Main table has not reached <日期>」并按间隔重试，写完之后才发布新水位。读侧照常返回上一代（D7），属预期。

## 10. 回滚

按做的反序退。每一步都独立，可以只退一步。

### 10.1 退 D4（同步定义改回内置任务）

```bash
.venv/bin/python scripts/apply_task_decisions.py --apply --phase rollback --record data/task-decisions/activate-<时间>.json
.venv/bin/python scripts/apply_task_decisions.py --apply --phase rollback --record data/task-decisions/disable-<时间>.json
systemctl restart fin-data
```

顺序不能反：先停定义，再开内置任务，任何时候同一命令只有一处调度。第二条会把 disable 记录里的全部行恢复（含 D1、D5）。只想恢复 D4 的 7 条内置任务时，不跑第二条，改用 SQL：

```sql
UPDATE cron_tasks SET enabled = 1
WHERE source_id IN ('a_stock_basic','hk_basic','etf_daily','fina_event_daily','hsgt_daily','block_trade_daily','rate_daily')
  AND id IN (<disable 记录里 prior.cron_tasks 中 enabled=1 的这几行 id>);
```

### 10.2 退 D1 / D5 停用

```bash
.venv/bin/python scripts/apply_task_decisions.py --apply --phase rollback --record data/task-decisions/disable-<时间>.json
systemctl restart fin-data
```

停用的任务到点时已被调度器注销，要重启才会重新注册。D1 回滚后开放平台产品会被两处同时刷新（部署前就是这样），只作为临时措施。

### 10.3 退策略 crontab 和 cleanup

```bash
crontab /root/backup/crontab-<STAMP>.txt
```

`cron_tasks` 里被删的行从 2.4 的备份里挑出对应 `INSERT` 恢复，然后重启。注意新代码里策略任务的命令已经删了，恢复行也跑不起来；要恢复到 APScheduler 跑策略，必须连代码一起回退。

### 10.4 退 21:00 刷新的 A 股部分

把 4.3 的 `FIN_DATA_MIRROR_CRON_SOURCES` 设回去，重启 fin-data。

### 10.5 退代码

切回部署前的提交，重启 fin-data、`:8002`、采集服务。代码回退之前先按 10.1 – 10.3 把库和 crontab 退回去：旧代码的调度器到点不检查 `enabled`。`event_hsgt` 不用手工处理：旧代码启动时 seed 会把 v1 改回 `is_current=1`、v2 置 0，两行都是 `registered + enabled=0`（10.1 之后）。

## 11. CI

`.github/workflows/ci.yml` 的 fin-data 步骤新增「One scheduling plane per collector」，跑 `scripts/check_task_inventory.py --fail-on-overlap`。以后有人把一个已归采集服务或同步定义的任务再加成启用的内置任务，或者在 crontab 里重复调度，CI 会失败。新增任务前先在 `cron/task_decisions.py` 里确定归属。

## 12. 这次没做的

| 项 | 现状 | 何时做 |
|---|---|---|
| 采集服务按源的发布节奏触发（复盘 8.1 第 4 项） | 间隔不变。Controller 只有 interval + TTL，没有日历和发布时刻触发；把日更作业的间隔拉长只会增加延迟，源侧 `valid_until` 已经会让它提前重采 | 随 D6 第 2 步（日历触发） |
| D6：Controller 运行状态迁 MySQL、加日历触发、承接同步定义、API 进程退出调度 | 未做 | 复盘阶段 1、2 |
| D8 其余数据集：`mkt_*` 记录模式数据集、补充产品、财务、公告 / 研报档案改读主表 | 只做了 5 个主表数据集的第一步 | 按复盘 8.2 逐个切换 |
| 清单「待定」：`fund_nav`、`sw_sector`、财务、`us_daily`、`quality_gate`、`hk_daily`、`ops_quality_daily_check` | 保持生产现状 | 逐项另行决定 |
| 清单「待确认」：`yahoo_cache_preheat` | 保持生产现状 | 确认用途后决定。`cleanup_tables` 已按 D9 清空配置，运行时不删任何行 |
| 研报快照 `open_research_snapshot` 每次采集都存一份全量版本，只增不删 | 不丢数据；索引只指向最新版本 | 体积成为问题时改为只存变化，不删历史 |
| D9 之后库只增不减，增长最快的是实时归档（全市场行情每分钟一代、资金流每 2 分钟一代） | 未设上限 | 部署后第一周每天记一次 `open_realtime_archive`、`open_market_snapshot` 的表大小，按实际增速规划磁盘或冷存储 |
| 实时归档只存不查 | 没有对外的历史实时查询接口，`realtime_archive.read` 可在库内取回 | 业务需要盘中历史时再加产品接口 |
| `rt_cls_concept_feed` 仍在 APScheduler 上 | 采集服务没有对应作业 | D6 实时 lane 承接时迁 |
| iFund crontab 交接 | `cron/external/ifund_crontab.txt` 是副本 | 合入 iFund 仓库后删掉该文件 |

[PR #300](https://github.com/benking007/ai-agent-platform/pull/300)（cron 超时按进程组切断、长短任务执行器隔离）与本次的同类改动重叠，不要和本分支一起合并。
