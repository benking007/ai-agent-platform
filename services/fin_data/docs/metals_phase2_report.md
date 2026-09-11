# 金属数据第二阶段实施记录

执行日：2026-09-11。生产 MySQL/TDSQL；所有新表 `observed_at` 为 UTC。
行情 `trade_date`、发行人 `as_of` 保留来源日期标签，不冒充同步交易时刻。
准确行数、覆盖日期、每张表最新三行、NULL 检查以 `metals_phase2_acceptance.json` 为准。

## 结构与身份

建表前五个名称全部不存在。迁移只含 CREATE TABLE IF NOT EXISTS，没有 ALTER、DROP、DELETE。

| 表 | 字段数 | 主键 |
|---|---:|---|
| metal_futures_daily | 16 | source, ts_code, trade_date |
| metal_member_position | 16 | source, trade_date, contract_code, aggregation_level, broker |
| metal_warehouse_daily | 12 | source, trade_date, metal, warehouse_id, metric |
| global_metal_etp_holdings | 16 | source, instrument_id, as_of, revision |
| global_metal_etp_flow | 18 | source, instrument_id, as_of, method |

所有表包含 source、observed_at、quality_flags(JSON)、raw_hash(SHA256)。数字缺失为 NULL。
主力映射并入日线 `contract_code`，未创建第六张 mapping 表。
固定 fund 级身份：1=GLD、2=GLDM、3=IAU、4=SLV，仅美国上市主产品，不重复统计其他上市地。
持仓数值修订追加 revision；相同输入重跑不更新 observed_at。历史下载不再附带昨日实物快照时，
保留此前已观察到的吨数/盎司/资产值。日线、会员、仓单、flow 以主键 upsert。

## 采集和历史口径

Tushare 复用现有 clients.tushare_client_pool.call：

- fut_mapping + fut_daily：AU.SHF、AG.SHF、CU.SHF，28 日窗口；连续主力未复权行情，附实际合约代码。
- fut_holding：按映射得到的实际主力合约和品种汇总分别查询，14 日窗口；多空分别排序。
  `aggregation_level=contract/product` 不混加。上游未入榜一侧的 0 转 NULL，变化值亦 NULL；真实变化 0 保留。
- fut_wsr：AU、AG，14 日窗口；单位 kg，metric=warehouse_receipts，注册仓单不等于全部库存。
- 响应达到 mapping/holding/daily 2000、wsr/FX 1000 行保守阈值即二分窗口；单日仍满则报错，拒绝静默截断。
- 每次请求间隔 0.65 秒；每项失败独立记录，后续项继续。检查点仅在该项提交后记成功。

发行人原始档案为 SPDR historical-archive GLD/GLDM XLSX、iShares 官网链接的 BlackRock
get-fund-document XML Historical worksheet。保留下载原文件与时间/SHA256 元数据。
SPDR 吨数全量；IAU/SLV 的长期覆盖是份额和 NAV，每日吨数仅来自能够绑定日期的当期官网快照。
IAU/SLV 历史缺吨数不反推、不填 0；GLD/GLDM 缺发行份额亦不拿成交量代替。

flow 从每个产品各日期最新 revision 顺序计算，分别使用两个方法：

```
tonnage_price_proxy = (tons_t - tons_previous) * 1000000 / 31.1034768 * FXCM_bid_close_t
shares_nav_proxy = (shares_t - shares_previous * split_factor) * NAV_per_share_t
```

价格为 Tushare XAUUSD.FXCM / XAGUSD.FXCM bid_close，180 日窗口，名义日期匹配。
未证明同日同一截点，全部标记 estimate_not_official_cash_flow / asynchronous_date_match。
每个产品每个日期保留两种方法的行，包括算不出的 NULL 行。缺前值、缺吨数、缺 NAV、缺价格均不造数。
2026-09-04 FXCM 黄金缺价，GLD/GLDM 当天吨数美元代理必须为 NULL。
份额与 NAV 反向大变的疑似拆并股日隔离为 NULL；其他日 split_factor=1 并标记 assumed，
没有将未验证的公司行为推测为官方调整因子。
日频 flow 只重算其近期 FX 窗口，避免用短窗口覆盖长期已计算值。

## 运行与断点

```bash
cd /root/workspace/ai-agent-platform/services/fin_data
set -a
source .env
source /etc/fin-data-prod.env
set +a
.venv/bin/python scripts/apply_metals_phase2.py
.venv/bin/python scripts/collect_metals.py \
  --start 20240901 --end 20260910 --fx-start 20041118 \
  --state data/metals/backfill_20260911 --resume --max-seconds 900
# 返回 3 表示达到单次时长预算，原命令续跑；返回 2 有独立失败待重试。
# flow 在 resume 时重算，保证补齐失败的 holdings/FX 后更新派生结果。
.venv/bin/python scripts/audit_metals_phase2.py --output docs/metals_phase2_acceptance.json
.venv/bin/python scripts/test_metals_phase2.py
.venv/bin/python scripts/test_metals_acquisition.py
```

进程通过 `data/metals.collect.lock` 互斥；不同 state 路径同样不并发写。
回填状态和原始文件：`data/metals/backfill_20260911/`；回填日志：`logs/metals_backfill_20260911.log`。
日任务原始文件与检查点：`data/metals/YYYY-MM-DD/`。

## 调度

只读核实现有 gold_pm_daily 为 APScheduler cron_tasks id=33，工作日 08:40，
freshness id=35 为工作日 09:30。为保持生产写入仅限五张新表和正常 ETF 新日期采集，
本任务不写 cron_tasks，采用独立 systemd timer：

- `/etc/systemd/system/fin-data-metals.timer`，工作日北京时间 18:16，Persistent=true，已 enable --now。
- `/etc/systemd/system/fin-data-metals.service`，调用仓内 scripts/run_metals_daily.sh。
- 避开 17:40/17:45 盘后批任务、18:30 研报批任务及早间贵金属采集。
- 采当天及此前 10 个自然日，流量近期 35 日；软时限 600 秒、systemd 硬时限 660 秒。
- 文件日志 `logs/metals_daily.log`，systemd 启停状态可用 journalctl -u fin-data-metals.service 查询。
- 已通过 bash -n、systemd-analyze verify、systemd-analyze calendar，timer 为 active。

## 两个 Bug

SLV：新增纯解析器 services/ishares_metals.py，支持新版 HTML 相邻 Tonnes in Trust/as-of，
以及 legacy AJAX 同一 JSON metric 内的 formattedValue/formattedAsOfDate。
旧逻辑用页面第一个 formattedAsOfDate，可能取到买卖价差日期；现在不借用其他字段日期。
_fetch_slv 先解析主页面，字段缺失则走 legacy AJAX；值或日期任一缺失即判不可用。
同日期官网与数据库差异留 warning，旧表 INSERT IGNORE 保持历史值。
真实采集验证：2026-09-10 官网 15316.88 吨，旧库 15339.36 吨保留；差 22.48 吨已输出 warning。
JSON 降级路径的日变化也改为与严格早于当前日期的历史比较，避免同日重采变成 0。

gold_pm：实时混合快照使用北京时间观察日作为 trade_date，collected_at 使用同一观察时刻；
ETF 持仓历史仍按发行人 as-of 写入。抓取实时金银价时捕获观察时间并传递到快照和四指标写入，
从而不把现价归到较早 ETF 日期。--date 仅允许该观察日，非法旧日期在任何抓取副作用前拒绝。
这张混合快照不代表各成分同一交易日收盘值；已有历史没有批量重写。

本地验证后重启 fin-data，/health 的 API、database、startup、scheduler_registration 均正常。
未运行会批量写其他旧表的 crawl_gold_pm 全采集；写入逻辑以 mock 数据库回归验证。

## 验证与边界

14 项新增回归覆盖：窗口边界、多空独立排名、缺失为 NULL、缺价与疑似拆并股、持仓幂等与修订、
失败隔离、SLV 双布局与日期绑定、AJAX fallback、官网旧库差异、观察日跨时区、历史日期写入拦截。
第一阶段离线 6 项测试亦通过。新 Python 文件 Ruff check / format --check 通过。
三个修改旧文件的 Ruff 与 HEAD 比较无新增检查问题，保留无关的既有 lint/格式债务。

没有新增 Python 依赖；没有 commit/push；没有访问或修改 services/myfund；没有修改现有表结构或删除数据。
没有抓取外部金属看板。生产主动写入仅五张新表和 SLV 正常采集 INSERT IGNORE（旧日期值未变）。

## 最终验收（2026-09-11）

444 个回填单元全部成功；首次完整运行与断点续跑均退出 0。
期货请求范围 2024-09-01—2026-09-10，实际交易日 2024-09-02—2026-09-10。

| 表/来源 | 行数 | 覆盖 |
|---|---:|---|
| metal_futures_daily | 1473 | AU/AG/CU 各 491 日；映射缺失 0 |
| metal_member_position | 51792 | 实际合约 48846、品种汇总 2946；三品种均 491 日 |
| metal_warehouse_daily | 2684 | AG 2213 行/490 日，AU 471 行/470 日 |
| holdings GLD | 5485 | 2004-11-18—2026-09-10 |
| holdings GLDM | 2063 | 2018-06-26—2026-09-10 |
| holdings IAU | 5443 | 2005-01-21—2026-09-10 |
| holdings SLV | 5132 | 2006-04-21—2026-09-10 |
| global_metal_etp_flow | 36246 | 每产品每日期两种代理，含 NULL 行 |

可计算美元流量共 17038 行：GLD 吨数代理 4595、GLDM 吨数代理 1876、
IAU 份额代理 5439、SLV 份额代理 5128；其余 19208 行按缺失原因保留 NULL。
GLD/GLDM 缺份额、IAU/SLV 缺长期吨数，因此不能把总行数当作有效流量覆盖数。
9/4 黄金缺价已核实，GLD/GLDM 流量为 NULL。

仓单存在 22 个来源缺口（AU 21 日、AG 1 日），已对每个品种/日期使用 trade_date 单日接口复查，
均返回 0 行；不是窗口截断，不补值。具体日期与原始空响应保存在 validation JSON。
上游还包含 293 条 AG 合计/总计，已标记 aggregate_do_not_sum_with_details；
2025-11-17 AU 同为 90426 kg 的“上期所交割库”别名一行标记 duplicate_alias_do_not_sum。
所有 2684 条原始行保留；需要汇总仓库明细时排除这 294 条，剩余 2390 条。

四个发行人全档案重复采集均 inserted_revisions=0；五张表各三条真实行再次 upsert，
affected_rows 均为 0，整表行数及含 observed_at/quality_flags 的校验和不变。
全量 resume 重算 flow 成功。所有新表 source/observed_at/quality_flags/raw_hash 非空。

完整字段和最新三行：`metals_phase2_acceptance.json`；幂等、仓单逐日空响应、测试与调度证据：
`metals_phase2_validation.json`。第一阶段未跟踪样例目录保留原状。
