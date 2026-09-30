# Tushare 本地化 P0 第一阶段：旧数据与旧同步服务处置方案

> ⚠️ 时效性说明（2026-09-30）
> 本文保留历史决策与规划原文；旧限频、US 日线只能逐证券及据此估算的调用量、耗时不再作为当前同步依据，其他历史内容不变。
> `hk_daily` 以 0.3s 间隔连续调用 6 次全部成功，旧“1 次/分钟～1 次/小时硬限频”假设不成立；按 `trade_date` 一次拉当天全市场，正常每日 cron 无该限频瓶颈。（2026-09-30 实测更新）
> `us_daily` 单页 8,000 行且支持 `offset`；实测 `2026-09-28` 数据 3 页拉全 17,913 只、约 4.5s。同步口径为按日分页 `per_trade_date_paged`，旧“最多 6,000 行、不能覆盖完整 universe、必须逐证券／per_symbol_full_universe”结论错误；一个交易日可需多次分页请求。（2026-09-30 实测更新）
> 本轮确认的 `jobs/rate_limit.py` 配置口径为 `us_daily` 60/min、1.2s，`hk_daily` 1/min、3600s；这是本地节流配置，不是上游硬限频，正常每日同步无实际约束。本文不据此推断历史回补的吞吐上限，亦不将日线实测外推至复权因子等接口。

> 状态：待评审，未执行。编制时间：2026-09-03（Asia/Shanghai）。
> 本轮边界：只读核验生产库与代码，仅新增本文档；未写生产库、未执行 DDL、未调用 Tushare、未修改或停止任务、未重启服务、未提交代码。
> 数据快照：成对键差核验为 2026-09-03 13:55～13:58；全表规模为 14:00～14:01。生产同步仍在运行，评审或实施前必须重新生成一致性快照。

## 1. 评审结论

推荐采用“规范化主表唯一写入 + `mirror_*` 只读兼容视图 + 单一调度入口”的目标方案：

1. `core_instruments`、`core_trade_calendar`、`market_daily_kline`、`market_daily_basic`、`market_adj_factor`、`fundamental_fina_indicator`、`fundamental_financial_statement` 是物理主表；基金净值新增 `fund_nav_daily`。ETF、申万行业先纳入统一 instrument master，再复用 `market_*` 日频表，不再新建平行行情链路。
2. `mirror_*` 不再定义为另一套事实表或缓存主表。完成迁移后，将原物理表带日期归档，并用同名、只读、不可写的兼容视图从主表投影旧 schema；归档观察至少 30 个自然日且不少于 20 个成功交易日，删除归档仍需用户单独确认。
3. 不能根据当前谁的行数更多来决定最终主表。A 日线中规范化表历史覆盖明显更全，但最新日失败；A 每日指标、复权因子和 A 财务指标则是 mirror 暂时更全。正确动作是把各侧可信独有数据补入规范化主表、补齐字段与来源，再把所有写入口收敛到主表。
4. 请求读穿透最终不得在 API 进程中直接写业务表。过渡期可复用其缺口判断，但写入必须调用统一 canonical sink；目标态 API 使用 SELECT-only 账号，缺口只提交 repair job，由独立 sync writer 处理。
5. 21:00 `data_mirror` 内存任务与 15:10/16:40/22:10 A 股增量任务合并：21:05 运行唯一的 A 股主增量，22:10 仅做对账后按缺口修复；HK、US 按各自闭市时区设置窗口。事件类任务保留当前业务窗口，但全部通过同一注册、运行、watermark、告警体系。
6. 当前 `findata@%` 账号拥有 SELECT、DML、CREATE、DROP、ALTER、CREATE VIEW 等库级权限，不符合硬隔离与最小权限要求。实施前必须拆分 API 只读、sync DML、临时 migration DDL、backup 四类账号。

## 2. 核验口径与限制

- 所有生产 SQL 仅使用 `SELECT`/`SHOW`/`COUNT`，连接会话设为只读；未打印凭据。
- 先通过 `information_schema.TABLES` 估算规模。最大表约 201 万行，主键/唯一键均覆盖连接列，因此成对差异采用索引键全量 `LEFT JOIN` 精确计数，无需不可靠抽样；结果同时抽查 10 个缺失键。
- mirror 日期是 `VARCHAR` 的 `YYYYMMDD`，canonical 日期是 `DATE`。连接时只在外侧值上做日期转换，以保留被连接表 `(instrument_id, date)` 或 `(ts_code, date)` 索引可用性。
- A 股日频完整性另按 `tushare_trade_cal` 检查。2025-09-02～2026-09-02 共 243 个开市日，六个 A 股日频集合均有日期出现、日期缺口为 0；但按标的的对称差仍很大，证明“有该日期”或 `MIN/MAX` 不能代表完整。
- `core_trade_calendar` 目前只有 SH/SZ，和 `tushare_trade_cal` 的 SSE/SZSE 各 6,209 日完全一致，开闭市标记差异为 0；本地没有 HK/US calendar，HK/US 精确逐日验收前必须先补齐权威交易日历。
- 行数是运行中数据库的时点快照。尤其 `fundamental_financial_statement`、`watermark` 和四张 `rt_*` 会被现有任务持续更新，切换前须在一个 REPEATABLE READ 只读一致性快照内重跑本节 SQL 口径。

## 3. 双份差异精确盘点

### 3.1 成对键差

业务键映射：A/HK 使用 `core_instruments.symbol = mirror.ts_code`；US mirror 使用不带 `.US` 的代码，映射 `core_instruments.code = mirror.ts_code AND market='US'`。`mirror_adj_factor` 是 A/HK/US 共用表，以下已按市场正确拆分后汇总。

| 疑似双份 | mirror：行数 / 标的 / 日期范围 | canonical：行数 / 标的 / 日期范围 | mirror 独有键 | canonical 独有键 | 最新日行数（mirror / canonical） | 结论与“以谁为准” |
| --- | --- | --- | ---: | ---: | --- | --- |
| `mirror_a_daily` ↔ `market_daily_kline` A | 419,721 / 5,570 / 2021-09-01～2026-09-02 | 1,330,664 / 5,570 / 2025-09-01～2026-09-02 | 29,795（含 57 行无 A instrument 映射） | 940,738 | 2026-09-02：5,547 / 1 | **主表用 canonical**。它的一年历史覆盖远多于 mirror；先补入 mirror 的可信独有键，尤其最新日 5,546 个缺口，再停 mirror 写入。 |
| `mirror_a_daily_basic` ↔ `market_daily_basic` A | 428,307 / 5,651 / 2022-06-08～2026-09-02 | 402,339 / 5,642 / 2022-06-08～2026-09-02 | 25,968（含 57 行无 A instrument 映射） | 0 | 2026-09-02：5,547 / 1 | **目标主表用 canonical，当前恢复源用 mirror**。先扩充 canonical 缺失列并迁入 25,968 键。 |
| `mirror_adj_factor` ↔ `market_adj_factor` | 2,014,204 / 8,418 / 2025-09-02～2026-09-02 | 2,014,006 / 8,409 / 2025-09-02～2026-09-02（US 到 09-01） | 198：A 141 + 未映射 57 行/9 代码 | 0 | A 09-02：5,559 / 5,512；HK 09-02：2,783 / 2,783；US 09-01：43 / 43 | **目标主表用 canonical，mirror 是当前超集**。先解决 9 个未映射代码并迁入 A 的 141 个键；HK/US 已键级一致。 |
| `mirror_a_fina_indicator` ↔ `fundamental_fina_indicator` A | 6,897 / 361 / 2008-12-31～2026-06-30 | 6,666 / 341 / 2012-03-31～2026-06-30 | 231 | 0 | 2026-06-30：30 / 7 | **目标主表用 canonical，当前恢复源用 mirror**。迁入 231 键并补字段映射；A 股覆盖本身仍明显不足，需正式回填。 |
| `mirror_hk_daily` ↔ `market_daily_kline` HK | 549,716 / 2,731 / 2025-07-02～2026-09-02 | 完全相同 | 0 | 0 | 2026-09-02：2,209 / 2,209 | **canonical 为主**；已满足键级切换条件，仍需字段 hash 对账后停写 mirror。 |
| `mirror_us_daily` ↔ `market_daily_kline` US | 41,176 / 9,971 / 2020-11-06～2026-09-02 | 36,844 / 9,961 / 2025-09-02～2026-09-01 | 4,332 | 0 | mirror 09-02：123；canonical 09-01：82 | **canonical 为主，但 4,332 键不得直接提升**：它们的 `source` 全为 NULL，应优先按 Tushare/已批准源重取或经字段 hash、时间和样本验收后标为 `legacy_unverified`。 |
| `mirror_hk_fina_indicator` ↔ `fundamental_fina_indicator` HK | 5,607 / 2,711 / 2024-03-31～2026-06-30 | 完全相同 | 0 | 0 | 2026-06-30：1,811 / 1,811 | **canonical 为主**；字段 hash 通过后停写 mirror。 |
| `mirror_us_fina_indicator` ↔ `fundamental_fina_indicator` US | 18,226 / 5,018 / 2025-09-06～2026-08-02 | 完全相同 | 0 | 0 | 2026-08-02：2 / 2 | **canonical 为主**；字段 hash 通过后停写 mirror。 |

抽样结果与任务状态相符：`mirror_a_daily` 的最新独有键从 `000001.SZ@20260902` 开始成片出现；canonical 独有键在 2026-05-29 等历史日期成片出现；A 复权最新独有键包括 `001232.SZ@20260902` 等；US 日线最新独有键包括 `AAPL@20260902` 等，且 source 为 NULL。

### 3.2 状态分叉与来源可追溯性

- 2026-09-02 的 canonical A 增量任务 `ops_jobs` 59、60、61 分别在 15:10、16:40、22:10 失败：一次为当日空响应，两次因 9 个新代码失败；23:30 的补缺任务 62 虽显示 done，实际只写入 1 行。因此“job done”不能替代表级完整性验收。
- 21:00 mirror 任务未持久化到 `cron_tasks`，但 `mirror_a_daily.cached_at=2026-09-02 21:00:03`、当日 5,547 行；`mirror_adj_factor.cached_at=21:00:10`。这证明它本次写入成功，也证明内存任务缺少可审计 run 状态。
- `market_daily_kline`、`market_daily_basic`、`market_adj_factor`、`fundamental_fina_indicator`、`fundamental_financial_statement` 均没有逐行 `source` 字段。除 `mirror_us_daily` 外，mirror 也无逐行来源字段，只能从调用代码推断为 Tushare，不能对历史行逐条举证。
- `mirror_us_daily` 中 20,118 行标记 `source=tushare`，21,058 行 source 为 NULL；全部 4,332 个 mirror 独有键均来自 NULL 组。
- `watermark` 中上述 canonical 目标使用 `source=tushare`，但 watermark 只能证明分区/标的进度，不能替代业务行 lineage。主表落地必须新增 `source`、`ingest_run_id`、`fetched_at/as_of` 和原始响应 hash。

### 3.3 无 canonical 对手的 mirror

| 表 | 精确规模与范围 | 判断 |
| --- | --- | --- |
| `mirror_fund_nav` | 14,768 行，85 基金，2011-03-30～2026-09-02 | 当前没有规范化净值主表；新建 `fund_nav_daily` 后迁移，历史行先标 `legacy_tushare_mirror`，再由回填验证。 |
| `mirror_sw_sector_daily` | 28,229 行，439 指数，2024-04-22～2026-09-02 | 先把 SW 指数纳入 `core_instruments`，OHLCV 写 `market_daily_kline`，PE/PB/市值写 `market_daily_basic`；不再保留 SW 专用事实表。 |

## 4. 单主表规范

### 4.1 最终主表集合

| 域 | 主表 | 角色与调整 |
| --- | --- | --- |
| Instrument master | `core_instruments` | 所有 A/HK/US 股票、ETF、场外基金、SW 行业指数的唯一标的主表；新增 `asset_type`、规范 exchange/market/source code。外部自然键是 `ts_code`，内部统一使用 `instrument_id`。 |
| 交易日历 | `core_trade_calendar` | 唯一日历主表，键为 `(market, trade_date)`；迁入现有 SSE/SZSE，并补齐 BJ/HK/US 权威日历与 calendar version。 |
| 未复权日线 | `market_daily_kline` | A/HK/US/ETF/SW 共用，键为 `(instrument_id, trade_date)`；通过 instrument 类型区分，不再按市场复制事实表。 |
| 每日指标 | `market_daily_basic` | A 每日估值、ETF/SW 可映射指标共用；补齐 mirror 中的 `close`、`turnover_rate_f`、`ps_ttm`、`dv_ttm`、`total_share`、`float_share`、`free_share` 等缺列。 |
| 复权因子 | `market_adj_factor` | A/HK/US 共用，键为 `(instrument_id, trade_date)`。 |
| 基金净值 | `fund_nav_daily`（新增） | 替代 `mirror_fund_nav`，键为 `(instrument_id, nav_date)`；净值日期不用伪装成 trade_date。 |
| 基金静态扩展 | `core_fund_profile`（新增） | 承接 `etf_basic` 中 track index、fund type、unit 等 `core_instruments` 不适合承载的属性。 |
| 财务指标 | `fundamental_fina_indicator` | A/HK/US 共用；补齐跨市场标准列和 `extra_json`，接受表仍是一报告期一行。 |
| 三大财务表 | `fundamental_financial_statement` | A/HK/US 共用，键为 `(instrument_id, report_type, end_date, statement_type)`；当前 A 仅 44 行/3 个 SZ 标的，是 P0 回填缺口。 |
| 财务事件 | `fundamental_dividend`、`fundamental_repurchase`、`fundamental_share_float`（新增规范名） | 替代 `fina_*`。事件同日可能多条，必须使用来源 event id；无稳定 id 时用规范化业务字段 hash，不能只用 `ann_date`。 |
| 非 Tushare 利率 | `rate_yc` | AkShare 来源且数据健康，保留为独立 canonical，不纳入 Tushare mirror 合并；后续可另案加 `rate_yield_curve_daily` 兼容名。 |
| 实时快照 | 4 张 `rt_*_snapshot` | 保留专用“每标的最新一行”语义，不并入历史日线；由独立低权限 snapshot writer 覆盖更新。 |

### 4.2 统一物理 DDL 契约

外部/API 自然业务键继续表示为 `ts_code + 业务日期`；物理主表以 `instrument_id + 业务日期` 唯一，并通过 `core_instruments.symbol` 暴露 `ts_code`。这避免代码变更、简称变更或不同市场同代码造成事实表重复。

日频主表应遵守以下模板，实际迁移以 additive DDL 和在线变更方案单独评审：

```sql
CREATE TABLE market_<dataset>_daily (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  instrument_id BIGINT UNSIGNED NOT NULL,
  trade_date DATE NOT NULL,
  -- 业务列：价格/因子 DECIMAL；大额数量和金额使用 DECIMAL(24,4)
  source VARCHAR(32) NOT NULL,
  source_record_updated_at DATETIME(6) NULL,
  as_of DATETIME(6) NOT NULL,
  fetched_at DATETIME(6) NOT NULL,
  ingest_run_id CHAR(36) NOT NULL,
  raw_hash BINARY(32) NULL,
  quality_status VARCHAR(16) NOT NULL DEFAULT 'UNVERIFIED',
  extra_json JSON NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
    ON UPDATE CURRENT_TIMESTAMP(6),
  PRIMARY KEY (id),
  UNIQUE KEY uk_<dataset>_instrument_date (instrument_id, trade_date),
  KEY idx_<dataset>_date_instrument (trade_date, instrument_id),
  KEY idx_<dataset>_source_fetch (source, fetched_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
```

补充约束：

- 所有业务日期使用 `DATE`，时间使用 UTC `DATETIME(6)`，API 再按市场时区展示；禁止继续使用 `VARCHAR(191/512)` 保存代码和日期。
- accepted canonical 每个业务键只保留当前赢家，`source` 表示赢家来源；多来源原始记录与变更历史进入 ingest/audit 表或对象存储，不能靠覆盖主表保存审计历史。
- 财务指标唯一键为 `(instrument_id, end_date)`，`ann_date` 是当前接受版本属性；原始修订历史由 ingest 层保存。财务表还需 `report_type` 和 `statement_type`；基金净值使用 `nav_date`；事件表使用稳定 event id/hash。
- 每张主表都必须有唯一键、日期索引、来源/批次 lineage、非空 source 和明确单位；写入统一使用幂等 upsert，不使用 `REPLACE`。
- 当前所有相关表均为 InnoDB、utf8mb4、无分区。约 200 万行的规模暂不值得在 P0 引入分区复杂度。达到约 5,000 万行、出现明确归档/扫描收益并完成压测后，再考虑按年 `RANGE COLUMNS(trade_date)`；MySQL 要求所有唯一键包含分区键，届时需同步调整主键设计，不能直接在线套分区。

### 4.3 mirror 的最终角色与迁移成本

推荐的唯一角色是“旧 API schema 的只读兼容视图”，而不是继续保留独立写表：

1. canonical 字段先扩成旧 schema 的无损超集，并完成键/值/来源对账。
2. 关闭所有 mirror writer 后，将物理表原子改名为 `archive_mirror_<name>_<YYYYMMDD>`。
3. 创建同名非可更新 view，通过 `core_instruments` 映射 `ts_code`、格式化日期和字段别名；US 对外去掉 `.US`。账号层只授予 SELECT。
4. 兼容视图至少保留两个发布周期；归档物理表至少观察 30 个自然日且不少于 20 个成功交易日。只有离线备份验证、无读取/写入依赖、用户再次确认后才删除归档。

迁移成本评估为中高：运行时代码中 10 张 mirror 涉及约 14 个直接读路径，另有 backfill 双写、APScheduler、统计任务和管理 refresh 路由；`mirror_fund_nav`、`mirror_sw_sector_daily` 尚无 canonical；`market_daily_basic` 和财务指标主表还不是 mirror 字段超集。兼容视图能降低调用方一次性改造风险，但不能跳过这些前置工作。

## 5. 旧同步服务处置矩阵

| 现有链路 | 当前事实 | 目标处置 | 切换门槛 | 回滚 |
| --- | --- | --- | --- | --- |
| ① 请求读穿透 `data_mirror/_cache.py` | 查 mirror 的 min/max，只补头尾；中间洞不可见；GET 可直接调 Tushare 并分块提交 mirror。 | **过渡期保留接口契约，写目标改为统一 canonical sink；目标态移除 API 直接写。** API 用 SELECT-only 账号，缺口提交去重 repair job；返回数据必须标注 source/as_of/stale。 | canonical 覆盖旧返回字段；repair queue 可用；API 双读 shadow 对账连续 5 个交易日通过。 | 配置切回旧物理 mirror 只读；不得同时恢复两套 writer。 |
| ② 21:00 `data_mirror` APScheduler | 内存注册、未进入 `cron_tasks`；默认写 a_daily/a_daily_basic/adj_factor/hk_daily/sw_sector_daily 5 表；使用工作日而非交易日历。 | **合并并退役。** A 主增量改为 21:05；HK 21:25；fund NAV 21:35；SW 21:45；任务只写 canonical。原 `/mirror/refresh` 改为创建 ops repair job。 | 新主增量连续 5 个交易日 PASS；旧/new 不重叠；全局 source limiter 和 distributed lease 生效。 | 先停新定义，再临时恢复旧任务一个窗口；保留归档表。 |
| ③ canonical 日增量 + 每日事件任务 | A 日线另有 15:10/16:40/22:10 三次全量式触发；事件任务为 16:20 HK basic、16:35 ETF、17:20 statements、17:25 fina event、17:30 HSGT、17:40 block trade、17:45 rate。 | **单一注册表、单一 scheduler/worker。** 15:10/16:40 退役；21:05 为唯一 A 主增量，22:10 只做 reconciliation/按缺口修复。事件窗口先保留，但统一 run id、锁、source policy、watermark、失败分类和告警。US 在次日 06:10 跑；23:30 保留质量门。 | 每个 dataset/market/window `max_instances=1`；任务持久化；失败不会推进 watermark；空响应不记 success；事件表新主表 ready。 | 每次只恢复一个旧 schedule id，避免双跑；使用切换前 task definition 快照。 |
| ④ 可恢复回填任务 | `tushare_adj_factor`、`tushare_daily_kline`、`tushare_financial` 已有分片、限速、重试、universe hash、watermark，但仍双写 canonical+mirror。 | **升级为唯一全量初始化/历史修复工具，不做日常定时全扫。** 扩展到 A/HK/US 日线、daily_basic、adj_factor、财务、fund NAV、ETF/SW 接线和事件表；切换后只写 canonical，repair manifest 保留。 | 所有 dataset 有 dry-run、断点恢复、幂等重放、批次事务、测试恢复演练；watermark 是 dataset×market×instrument×source。 | 根据 manifest 回放 before image 或从备份恢复目标 shard；watermark 与数据同事务回滚。 |

### 5.1 收敛后的文字架构图

```text
版本化 sync_definitions / 单一 Scheduler
                  |
                  v
        ops_jobs + 分布式租约(max_instances=1)
                  |
                  v
 Source Adapter -> 全局限速/重试/错误分类 -> normalize + validate
                  |                            |
                  |                            v
                  +----------------------> canonical sink
                                               |
                           +-------------------+------------------+
                           v                                      v
       watermark(dataset×market×instrument×source)     ingest/run lineage
                           |
                           v
      trade_cal×有效标的逐日对账 -> repair queue/DLQ -> 失败告警

API 进程(SELECT-only) -> canonical 表/兼容视图
API cache miss        -> 仅提交 repair 请求，不直接写业务表
mirror_*              -> canonical 的只读兼容视图
```

## 6. 旧数据处置矩阵

以下规模均为 2026-09-03 14:00～14:01 的精确 COUNT 快照。

| 旧表/表组 | 现状规模与健康度 | 处置建议 | 前置条件 | 建议窗口 |
| --- | --- | --- | --- | --- |
| `mirror_a_daily` | 419,721 行；最新日 5,547；与 canonical 双向有大缺口 | 将可信独有键补入 `market_daily_kline`；停写后归档物理表并建兼容 view | 29,795 独有键分类；57 无映射行解决；字段 hash/来源验收；读取切换 | Phase 1 迁移，Phase 3 归档 |
| `mirror_a_daily_basic` | 428,307 行；canonical 是其键级子集 | 扩 canonical 列，迁入 25,968 独有键，后改 view | 缺列落地；57 无映射行解决；逐日对账 | Phase 1，Phase 3 归档 |
| `mirror_adj_factor` | 2,014,204 行；比 canonical 多 A 141 + 未映射 57 | canonical 主表化，解决代码后补齐，再改 view | 9 个代码映射；A/HK/US 分市场 hash 对账 | Phase 1，Phase 3 归档 |
| `mirror_a_fina_indicator` | 6,897 行/361 标的；比 canonical 多 231 键 | 补齐 `fundamental_fina_indicator` 后改 view；另做 A 全量回填 | 字段别名/单位/报告期映射；来源标记 | Phase 1 |
| `mirror_hk_daily` | 549,716 行；键级与 canonical 完全一致 | 字段 hash 通过后直接停写、归档、view | HK 交易日历；5 日 shadow read；API 回归 | Phase 1/3 |
| `mirror_hk_fina_indicator` | 5,607 行；键级完全一致 | 字段 hash 通过后停写、归档、view | 跨市场字段投影无损 | Phase 1/3 |
| `mirror_us_daily` | 41,176 行；4,332 独有键全为 source NULL | 不盲拷；优先 Tushare/批准源重取，无法重取的标 `legacy_unverified` 隔离；最后改 view | 用户确认来源策略；US calendar；样本/价格/拆股校验 | Phase 1，可能延长至 Phase 2 |
| `mirror_us_fina_indicator` | 18,226 行；键级完全一致 | 字段 hash 通过后停写、归档、view | US code 映射、币种/报告类型投影 | Phase 1/3 |
| `mirror_fund_nav` | 14,768 行/85 基金；无 canonical | 新建 `fund_nav_daily`，迁移并回填；最后改 view | fund instrument master、净值单位、来源和修订规则 | Phase 1/2 |
| `mirror_sw_sector_daily` | 28,229 行/439 指数；无 canonical | SW 标的进 core；拆入 `market_daily_kline/basic`；最后改 view | SW code/version、OHLC 与估值字段映射 | Phase 1/2 |
| `market_daily_kline` | 1,917,224 行：A 1,330,664、HK 549,716、US 36,844 | **保留并强化为唯一日线主表** | lineage 列、ETF/SW instrument 接线、逐日质量规则 | Phase 1 |
| `market_daily_basic` | 402,339 行，A 股 | **保留并强化为唯一每日指标主表** | 补 mirror 缺列和 25,968 键 | Phase 1 |
| `market_adj_factor` | 2,014,006 行：A 1,332,907、HK 665,014、US 16,085 | **保留并强化为唯一复权主表** | 198 个差异键处置、source lineage | Phase 1 |
| `fundamental_fina_indicator` | 30,499 行：A 6,666、HK 5,607、US 18,226 | **保留主表**；A 覆盖仅 341 标的，需全量回填 | 字段超集、报告期/币种规则、A universe | Phase 1/2 |
| `fundamental_financial_statement` | 64,592 行：A 44、HK 15,399、US 49,149 | **保留主表**；A 近乎空白，P0 回填 | A/HK/US calendar/universe；三表一致性 | Phase 1/2 |
| `tushare_a_stock_basic` | 5,837 行；与 core A 交集 5,836，旧表独有 1，core 独有 126 | `core_instruments` 主表；旧表归档后建兼容 view | 127 个键差分类；所有读路径切换 | Phase 1/3 |
| `tushare_trade_cal` | 12,418 行；与 core SH/SZ 键和开闭市标记 100% 一致 | `core_trade_calendar` 主表；旧表改兼容 view | 旧读取切换；补 BJ/HK/US；calendar version | Phase 1/3 |
| `fina_dividend` | 6 行/6 标的，仅 2026-09-01 | 迁入 `fundamental_dividend` 并历史回填；旧表 view | event key、去重、至少一年回填对账 | Phase 1/2 |
| `fina_repurchase` | 155 行/154 标的，2026-09-01～09-02 | 迁入 `fundamental_repurchase` 并历史回填；旧表 view | 同上；区分公告/进度更新 | Phase 1/2 |
| `fina_share_float` | 2 行/2 标的，仅 2026-09-01 | 迁入 `fundamental_share_float` 并历史回填；旧表 view | event key、持有人同日多行规则 | Phase 1/2 |
| `rate_yc` | 250 行，单曲线，2025-09-01～2026-09-02；source=akshare | 保留现表和现任务，明确排除在 Tushare 合并外 | 单位/期限完整性、AkShare source policy | 继续运行；Phase 2 统一监控 |
| `etf_basic` | 1,829 行，更新到 2026-09-02；当前 0 个代码映射进 core | 数据健康，先保留；建立 ETF instrument + `core_fund_profile` 后改兼容 view | ETF code/市场归一、1,829 条全映射 | Phase 1/2 |
| `etf_daily` | 467,685 行/2,146 代码，2025-09-01～2026-09-02；最新日 2,110 行 | 数据健康，迁入统一 `market_daily_kline`；旧表 view | ETF master、退市/无 basic 的代码分类、字段 hash | Phase 1/2 |
| `hk_basic` | 2,783 行，更新到 2026-09-02；全部映射 core，core HK 另多 3 | `core_instruments` 主表，补核 3 个差异后改 view | 字段 hash、list status/board 扩展表 | Phase 1/3 |
| 4 张 `rt_*_snapshot` | 14:01 分别 A 5,569、HK 3,962、ETF 1,040、SW 180 行，均为 2026-09-03 活跃快照 | **保留，不迁历史主表、不归档停用**；限定为 volatile serving table | 独立 snapshot writer、TTL/freshness、SELECT-only API | Phase 0 保持；Phase 2 纳入统一监控 |

## 7. 分阶段执行计划

| Phase | 动作 | 验证/放行条件 | 回滚 | 需用户确认 |
| --- | --- | --- | --- | --- |
| Phase 0：备份与基线 | 由 backup/DBA 账号使用 `mysqldump --single-transaction --quick --skip-lock-tables` 备份本文全部目标表、view、DDL、trigger/event 和任务定义到既有备份系统或 `/var/backups/fin-data/tushare-localization/<timestamp>/`；生成 SHA-256、表级 COUNT/范围/键差清单；在隔离库试恢复。拆分 API/sync/migration/backup 权限；冻结迁移期间的 schema 版本，不停现有任务。 | 备份校验和通过；隔离库可恢复；一致性快照留档；所有目标表有 `SHOW CREATE`；账号权限矩阵通过；当前任务/开关/cron 定义可重建。 | 本阶段只读/备份，无业务回滚；账号切换若失败则恢复原连接配置，但不得删除原账号。 | 备份位置、保留期、恢复演练窗口；账号拆分；source precedence；是否接受推荐的“不在 P0 分区”。 |
| Phase 1：主表规范与读取路由 | additive DDL 补 lineage/字段；新增 `fund_nav_daily`、`core_fund_profile`、三张财务事件主表；ETF/SW/基金进 instrument master；把 mirror 独有可信键迁入 canonical，US NULL-source 独有键隔离/重取；所有读路由先 shadow read，再切 canonical。回填 handler 改为只写 canonical。 | 每对业务键双向差为 0 或进入批准的 quarantine；共同键字段 hash 差为 0；`trade_cal open × 有效标的 - 明确停牌/不适用例外` 逐日无缺口；HK/US calendar 齐；API golden response 一致；所有测试只通过项目 `run_tests.sh` 执行，禁止裸 `pytest`。连续 5 个交易日 shadow PASS。 | 读取 flag 切回旧物理 mirror；additive DDL 保留；按 manifest 回滚迁移 shard；不删除任何旧表。 | US 4,332 NULL-source 键的重取/隔离策略；新表命名；字段/单位映射；异常键白名单。 |
| Phase 2：调度收敛 | 上线唯一 sync scheduler/worker 与 versioned definitions；启用 21:05 A 主增量、21:25 HK、21:35 fund NAV、21:45 SW、次日 06:10 US、22:10 conditional repair；保留事件原窗口但统一 run/watermark/alert；在 soak 通过后停 15:10/16:40 全拉和 21:00 mirror cron。 | 同一 concurrency key 无重叠；每个 run 有持久化状态；失败/空响应不推进 watermark；注入 429/timeout/DB error 可恢复；逐日键集合和 freshness SLA 连续 10 个交易日 PASS；23:30 quality gate 能发现“仅 1 行但 job done”。 | 先关闭新 schedule，再一次只恢复一条旧任务；按 Phase 0 task 快照恢复；canonical 数据不回滚。 | 调度窗口和 SLA；正式停旧 schedule 的变更窗口；告警渠道与值班人。 |
| Phase 3：旧表归档/停写/删除 | 原子改名物理 `mirror_*`/旧基础表为带日期 archive，创建同名只读兼容 view；移除旧写权限和代码入口；观察至少 30 自然日且不少于 20 个成功交易日。观察期后，仅在再次备份和用户批准后删除 archive；兼容 view 保留两个发布周期或按调用审计退出。 | 数据库无对旧物理表 DML；视图查询与 API 契约一致；所有 canonical 每日质量 PASS；备份可恢复；调用日志无未迁消费者。 | 删除/改名 view，将 archive 原子改回旧表；必要时临时恢复单一旧 writer，严禁与新 writer 并行。 | 每张 archive 的最终删除清单和日期；兼容 view 退役版本；不可逆删除单独审批。 |

### 7.1 每阶段统一验收口径

1. **键级**：对每对旧/新表做双向 `LEFT JOIN`；结果必须为 0，或每个非 0 键都存在有负责人、原因、到期日的 quarantine 清单。
2. **交易日级**：以 `core_trade_calendar` 为唯一日历，对每个开市日检查 run 状态、数据日期存在性和 expected key set；expected key set 为“当日有效标的 - 已明确分类的停牌/无权限/不适用”，不能只检查 `MIN/MAX`。
3. **字段级**：对共同业务键生成规范化 hash；日期、单位、NULL、精度、US code、财务报告类型转换后 hash 必须一致。价格还需 OHLC 关系、非负成交量、复权因子正值检查。
4. **来源级**：每行 source/run/fetched_at 可追溯；fallback 必须显式标记，NULL source 不得静默成为 canonical winner。
5. **任务级**：同步成功与质量 PASS 分离。run done 但 gap_count>0 必须整体 WARN/FAIL，不能出现 2026-09-02 “仅 1 行却 done”的假绿。
6. **测试级**：实现阶段只运行仓库批准的 `run_tests.sh`，禁止裸 `pytest`；至少覆盖双写移除、view 契约、watermark 不误推进、日历缺口、任务互斥和回滚开关。

## 8. 主要风险与依赖

- **运行中数据漂移**：本文是时点快照，实施前必须重跑同口径并保存 snapshot time；不能拿 information_schema 的估算行数做迁移验收。
- **来源缺失**：多数旧表无逐行 source，尤其 US 的 4,332 个独有键全部 source NULL；不得用表名推断后直接升格。
- **日历缺口**：HK/US calendar 目前不在 `core_trade_calendar`，先补日历再谈完整性；自然工作日 fallback 只能是 BLOCKED/UNKNOWN，不能 PASS。
- **instrument 覆盖**：ETF 尚未进入 core；A basic 有 1 个 legacy-only/126 个 core-only；HK core 多 3；adj 有 9 个未映射代码。映射问题必须在事实迁移前解决。
- **字段不无损**：canonical daily_basic 与财务指标不是 mirror 字段超集；先扩字段或 `extra_json`，否则兼容 view 会丢字段。
- **权限过大**：现有服务账号可 DROP/ALTER。迁移前完成账号拆分，API 只读是停止请求写入的硬保证，而不是依赖代码约定。
- **双调度风险**：切换必须遵循“先验证新任务未启用写入 → 停旧 → 启新 → 观察”的单写者顺序；回滚也只能一次恢复一个旧入口。
- **备份与删除**：任何 rename/drop 前都需要可验证的库外备份与隔离恢复演练；Phase 3 删除不随本方案自动授权。

## 9. 评审需确认的决策

建议用户按以下默认项确认或修改：

1. 接受 `market_*`/`fundamental_*` 为唯一物理主表、`mirror_*` 最终只做只读兼容 view。
2. 接受 US 4,332 个 NULL-source 独有键“优先重取，无法证明则 quarantine”，不直接批量拷入 canonical。
3. 接受新增 `fund_nav_daily`、`core_fund_profile` 和三张 `fundamental_*` 事件表；ETF/SW 行情复用 `market_*`。
4. 接受 P0 不做表分区；达到明确容量阈值后另案评审。
5. 接受推荐调度窗口与 5/10 个交易日的切换 soak 门槛。
6. 确认备份位置/保留期、最小权限账号拆分和 Phase 3 每张归档表的单独删除审批。
