# Tushare 最高权限开通后的 fin-data 补拉实施方案

> ⚠️ 时效性说明（2026-09-30）
> 本文保留历史决策与规划原文；旧限频、US 日线只能逐证券及据此估算的调用量、耗时不再作为当前同步依据，其他历史内容不变。
> `hk_daily` 以 0.3s 间隔连续调用 6 次全部成功，旧“1 次/分钟～1 次/小时硬限频”假设不成立；按 `trade_date` 一次拉当天全市场，正常每日 cron 无该限频瓶颈。（2026-09-30 实测更新）
> `us_daily` 单页 8,000 行且支持 `offset`；实测 `2026-09-28` 数据 3 页拉全 17,913 只、约 4.5s。同步口径为按日分页 `per_trade_date_paged`，旧“最多 6,000 行、不能覆盖完整 universe、必须逐证券／per_symbol_full_universe”结论错误；一个交易日可需多次分页请求。（2026-09-30 实测更新）
> 本轮确认的 `jobs/rate_limit.py` 配置口径为 `us_daily` 60/min、1.2s，`hk_daily` 1/min、3600s；这是本地节流配置，不是上游硬限频，正常每日同步无实际约束。本文不据此推断历史回补的吞吐上限，亦不将日线实测外推至复权因子等接口。

> 状态：阶段 A 与 P0 财务试点已完成；全量未启动。编制/试点日期：2026-09-02（Asia/Shanghai）。  
> 固定范围：最近 1 年，名义闭区间为 `2025-09-02 ~ 2026-09-02`。行情与复权因子的实际右端点必须收敛到各市场“已经收盘且 Tushare 已完成发布”的最后交易日；不得把尚未发布的 2026-09-02 当成空数据成功。  
> 接口细节参考：`/root/.agim-workspaces/users/usr_91b202bfdbfc/agim/PROJECTS/tushare-api-full-reference.md`。本文只摘取本次需要的接口、限量和映射，不复制全量参考。

## 1. 目标、边界与实施结论

目标是在不改表结构的前提下，利用已经开通的 Tushare 最高权限，补齐以下最近一年数据，并形成可中断续跑、可验证、可回退的正式执行路径：

- 港股/美股财务指标及三大财务报表；
- A 股、港股、美股复权因子；
- 港股、美股日线及 canonical 滞后。

初稿阶段只新增本文档。2026-09-02 的第一步实施仅完成有限频限探查、HK 3 + US 3 dry-run、HK 20 + US 50 财务试点及只读对账；未启动全量 bgjob，未建表或 `ALTER`，未提交或推送，未重启服务，未修改 root crontab，也未执行 `reset/checkout/clean`。

实施结论如下：

1. `market_daily_kline`、`market_adj_factor`、`fundamental_fina_indicator`、`fundamental_financial_statement` 是 canonical；`mirror_*` 是 Tushare 兼容查询/对账层，不能反客为主。
2. 日线和复权因子尽量双写 canonical 与既有 mirror；财务指标双写 canonical 与对应的 HK/US indicator mirror。三大表没有 HK/US 专用 mirror，按报告期聚合后只写现有 `fundamental_financial_statement`，不为本轮新增表。
3. 本轮 backfill 使用 `tushare_only` 源策略。美股日线既有的 Yahoo/Google fallback 可保留给日常服务，但不得静默参与这次 Tushare 权限验收，也不得推进 `source=tushare` 的水位。
4. 初次一年回补显式使用固定开始日，禁止用全表 `MAX(trade_date)` 推导起点；全局最大日期会跳过缺失标的。后续续跑才读取标的级或市场级 watermark。
5. 全量任务使用应用内 bgjob/任务系统，`max_instances=1`，不接 root crontab。dry-run 和小批量试点在前台、有人值守时执行。

## 2. 已知基线与数据量口径

直接采用既有盘点，不在本方案编制阶段重复连接数据库核查：

| market | `core_instruments` 标的数 | 本次涉及的数据集 |
| --- | ---: | --- |
| HK | 2,783 | 财务、复权因子、日线 |
| US | 26,662 | 财务、复权因子、日线 |
| SZ | 3,120 | 复权因子 |
| SH | 2,501 | 复权因子 |
| BJ | 341 | 复权因子 |

已知缺口为：HK 财务指标仅 7 只、US 财务指标仅 1 只；HK/US 复权因子为 0；A 股复权因子只覆盖 2026-04-30 起约 3~4 个月；US canonical 日线仅 9,961/26,662 且停在 2026-08-18，HK canonical 日线仅 2,672/2,783 且停在 2026-08-19，而对应 mirror 已到 2026-09-01。

下文调用次数是最坏情况下的计划量，按一年约 250 个交易日估算。dry-run 会只读计算 mirror 与 canonical 的键差，已有且来源可信的数据可减少实际上游调用，但不得据此提前削减本方案的限频和运行窗口。

## 3. 统一任务模型

### 3.1 Universe 与代码映射

所有任务都从同一份静态快照开始：

```sql
SELECT id, symbol, code, market, exchange, list_status,
       list_date, delist_date, currency
FROM core_instruments
WHERE market = %s
ORDER BY id;
```

- master universe 只按 `market` 过滤，以保持与既有 2,783/26,662/3,120/2,501/341 的盘点口径一致。
- 每个交易日的“应有标的”可再用 `list_date <= trade_date` 且 `delist_date IS NULL OR delist_date >= trade_date` 计算，避免把尚未上市或已退市标的计为空洞。
- A 股传 Tushare 的 `ts_code` 使用 `symbol`，例如 `600000.SH`；港股使用五位补零且带 `.HK` 的 `symbol`；美股接口传 `code`，不带内部 `.US` 后缀。
- 任务启动后将 universe 的有序 ID/代码清单和 SHA-256 摘要写入运行日志/产物；一次 run 中不热更新 universe，新增标的进入下一次 run。

### 3.2 事务、幂等和写入批量

- API 抓取与标准化在事务外完成；每个逻辑 shard 在一个短事务中完成 canonical upsert、mirror upsert、校验查询和 watermark 推进。
- 数据库 `executemany` 固定每 500 行一块，但一个逻辑 shard 的所有块通过校验后才提交；不能沿用“每 500 行立即 commit、异常吞掉”的 read-through cache 语义。
- canonical 与 mirror 任一写入失败、键映射失败、结果疑似截断或校验为 critical，整个 shard 回滚，水位不推进。
- MySQL 的 affected rows 不能作为逻辑写入数；`rows_written` 按成功标准化并参与 upsert 的唯一业务键数统计。

### 3.3 Watermark 契约

复用现有 `watermark(target, source, watermark_key, watermark_value)` 表和 `sync/watermark.py` 的键格式：

```text
watermark_key = <dataset>::<MARKET>::<instrument-or-ALL>::tushare
```

示例：

- `target=market_daily_kline, source=tushare, watermark_key=us_daily::US::AAPL::tushare`
- `target=market_daily_kline, source=tushare, watermark_key=hk_daily::HK::ALL::tushare`
- `target=market_adj_factor, source=tushare, watermark_key=adj_factor::SZ::ALL::tushare`
- `target=fundamental_fina_indicator, source=tushare, watermark_key=hk_fina_indicator::HK::00700.HK::tushare`
- `target=fundamental_financial_statement, source=tushare, watermark_key=us_income::US::NVDA::tushare`

`watermark_value` 统一保存 ISO 日期 `YYYY-MM-DD`，语义是该 key 已经验证并提交的连续 `covered_through`：

- 日线/复权因子为最后完整交易日；
- 财务接口为已经完整查询、无截断并落库的报告期查询窗口右端点，而不是简单取返回行的最大 `end_date`；
- 上游报错、429、空响应、疑似截断、部分映射或任一目标表写入失败，均不推进；
- 确定在窗口外上市/已退市可按元数据分类为 `expected_empty`。其他空响应只记 attempt/checkpoint，不冒充完成水位；US 财务官方只覆盖主要股票和中概股，不能用“26,662 只均有财务行”作为完成条件。

为避免一个坏标的阻断整个多日任务，bgjob cursor 与数据 completeness watermark 分工：cursor 保存“本次 run 扫到哪里”，watermark 保存“该数据对象已完整落到哪里”。建议 cursor 至少包含：

```json
{
  "run_id": "...",
  "dataset": "us_income",
  "market": "US",
  "universe_hash": "...",
  "shard_no": 17,
  "last_instrument_id": 12345,
  "last_trade_date": "2026-01-08",
  "succeeded": 0,
  "verified_empty": 0,
  "retryable_failed": 0,
  "permanent_unsupported": 0
}
```

恢复时只从最后一个已提交 shard 的下一项开始；正在处理但未提交的 shard 整体重放。幂等 upsert 允许安全重放。

## 4. 数据集设计

### 4.1 港股/美股财务

#### 接口、参数与分页

每个标的在报告期窗口 `20250902~20260902` 调四个接口：

| market | 指标接口 | 三大表接口 | 调用参数 | 单次上限/截断处理 |
| --- | --- | --- | --- | --- |
| HK | `hk_fina_indicator` | `hk_income`、`hk_balancesheet`、`hk_cashflow` | `ts_code=<五位代码.HK>, start_date, end_date`；不传 `period/ind_name` | indicator 按官方正文保守视为 200 行；三大表每接口 10,000 行。命中上限即判疑似截断，按季度 `period` 重拉 |
| US | `us_fina_indicator` | `us_income`、`us_balancesheet`、`us_cashflow` | `ts_code=<code>, start_date, end_date`；不传 `period/ind_name/report_type` | indicator 保守视为 200 行；三大表每接口 10,000 行。命中上限时按 `period`，必要时再按 `report_type=Q1..Q4` 拆分 |

一年窗口通常只有约 4 个报告期，indicator 一次请求足够。三大表是 `ind_name/ind_value` 长表，单只大公司一年也可能有数百到数千行；返回数等于上限时不能落库并推进水位，必须按季度重拉、去重后再写。

#### 目标表与字段映射

财务指标采用双写：

- HK：`mirror_hk_fina_indicator` + `fundamental_fina_indicator`
- US：`mirror_us_fina_indicator` + `fundamental_fina_indicator`

mirror 保留现有精简字段；canonical 只保存跨市场可比指标。关键别名映射为：

| canonical | HK 来源 | US 来源 |
| --- | --- | --- |
| `ann_date` | 无稳定字段则 `NULL` | `notice_date` |
| `roe` | 有则同名，否则 `NULL` | `roe_avg` |
| `roa` | 有则同名，否则 `NULL` | `roa` |
| `grossprofit_margin` | `gross_profit_ratio` | `gross_profit_ratio` |
| `netprofit_margin` | 可得则映射，否则 `NULL` | `net_profit_ratio` |
| `yoy_netprofit`, `netprofit_yoy` | `holder_profit_yoy` | `parent_holder_netprofit_yoy` |
| `yoy_revenue`, `or_yoy` | `operate_income_yoy` | `operate_income_yoy` |
| `basic_eps`, `dt_eps`, `bps` | `basic_eps`, `diluted_eps`, `bps` | `basic_eps`, `diluted_eps`,可得则 `bps` |
| `ocfps` | `per_netcash_operate` | 可得则同义字段，否则 `NULL` |

同一个 `(ts_code,end_date)` 若上游返回多个口径，必须先确定性去重：优先正式/年度口径，其次非空指标更多者，最后按稳定的 `report_type/ind_type` 排序；发现值冲突时记 quality issue，不允许依赖 DataFrame 原始顺序覆盖。

财务三大表只写 `fundamental_financial_statement`，不新建 mirror。处理方式不是逐个 `ind_name` 直接 upsert，而是先按 `(instrument_id, report_type, end_date, statement_type)` 聚合：

- `statement_type`：income → `income`，balancesheet → `bs`，cashflow → `cf`；
- `report_type`：US 优先用 `ind_type=Q1/Q2/Q3/Q4`；HK 先用同 `ts_code/end_date` 的 indicator `report_type`，无法关联时用稳定值 `NA`，禁止猜测非自然年公司的季度；
- `items_json`：保存该组完整的 `{ind_name: ind_value}` 及必要元数据，重复指标名必须显式记录冲突，不能静默丢行；
- `currency`：优先接口/indicator 币种，缺失时用 `core_instruments.currency`，HK/US 默认值只作为最后兜底；
- 核心检索列从 `items_json` 的版本化别名字典提取，例如收入（营业额/营业收入/净销售额）、经营利润、净利润/归母净利润、资产合计、负债合计、股东权益、经营/投资/筹资现金流净额；未匹配保留在 JSON，列值为 `NULL`。

现有 `crawl/crawl_financial_statement.py` 的 A 股宽表映射及数字代码推导不能直接复用于 HK/US；长表必须先聚合，`instrument_id` 必须通过 `core_instruments` lookup，不能由代码强转整数。

#### 幂等键、水位与批量

| 目标 | 幂等业务键 | watermark 粒度 |
| --- | --- | --- |
| `mirror_hk_fina_indicator` | `(ts_code,end_date)` | `hk_fina_indicator::HK::<symbol>::tushare` |
| `mirror_us_fina_indicator` | `(ts_code,end_date)` | `us_fina_indicator::US::<code>::tushare` |
| `fundamental_fina_indicator` | `(instrument_id,end_date)` | 与相应 indicator mirror 同事务推进 |
| `fundamental_financial_statement` | `(instrument_id,report_type,end_date,statement_type)` | 四个市场接口分别建 key，不能共用一个“finance”水位 |

API 微批为 100 个标的；每个标的四个接口串行，标的间初始也串行。数据库每 500 个聚合行执行一次 `executemany`。indicator 双写与其 watermark 同事务；三大表各自独立事务和水位，避免 income 成功掩盖 cashflow 失败。

### 4.2 复权因子

#### 抓取策略

| market | 接口与参数 | 策略及原因 |
| --- | --- | --- |
| SZ/SH/BJ | `adj_factor(trade_date=YYYYMMDD)` | 每个交易日一次全 A 市场响应，然后按 `core_instruments.market` 分成三份写入；若覆盖不足，才对缺失代码调用 `ts_code,start_date,end_date` 补洞 |
| HK | `hk_adjfactor(trade_date=YYYYMMDD)` | 单日核心股票 universe 小于 6,000 行上限，按日拉最快；命中 6,000 或核心覆盖异常时改为缺失标的逐只拉 |
| US | `us_adjfactor(ts_code=<code>,start_date,end_date)` | 单日全市场约 26,662 只，高于 15,000 行上限且接口无可靠分页参数；必须逐标的一次拉一年 |

A 股 `adj_factor` 返回 `adj_factor`；HK/US 返回 `cum_adjfactor`，统一映射为 canonical/mirror 的 `adj_factor`。`close_price` 和 US `exchange` 用于校验及日志，但现有目标表没有对应列，不做 DDL，不持久化这些附加字段。

#### 目标、幂等和水位

- canonical：所有市场写 `market_adj_factor`，业务键 `(instrument_id,trade_date)`。
- mirror：所有市场写现有 `mirror_adj_factor`，业务键 `(ts_code,trade_date)`。A/HK 保留 Tushare ts_code；US 使用大写裸 `code`。该表没有 market/source 元数据，所以 canonical 是唯一事实来源，mirror 仅用于兼容与对账。
- 水位：
  - A 股三个逻辑分区分别使用 `adj_factor::SZ::ALL::tushare`、`adj_factor::SH::ALL::tushare`、`adj_factor::BJ::ALL::tushare`；同一次上游调用可共享响应，但每个分区只在自身写入和覆盖校验通过后推进。
  - HK 使用 `hk_adjfactor::HK::ALL::tushare`。
  - US 使用 `us_adjfactor::US::<code>::tushare`。
- 日期型 shard 一次处理 5 个交易日、每个交易日独立 commit/checkpoint；US 一次 100 个标的、每个标的独立 commit/checkpoint。写入仍按 500 行分块。

因累计复权因子可能随公司行动回刷，watermark 只证明时间覆盖，不证明历史值永不变化。全量完成后，日常增量至少重叠最近 5 个交易日；出现拆股/分红或因子突变时重拉该标的本方案的一年窗口。

### 4.3 港股/美股日线

#### 抓取策略与目标

| market | 接口与参数 | 目标表 | 原因 |
| --- | --- | --- | --- |
| HK | `hk_daily(trade_date=YYYYMMDD)` | `market_daily_kline` + `mirror_hk_daily` | 单日核心 universe 2,783，小于 5,000 行上限；约 250 次请求覆盖一年 |
| US | `us_daily(ts_code=<code>,start_date,end_date)` | `market_daily_kline` + `mirror_us_daily` | 单日全市场远超 6,000 行上限；逐标的一次一年约 250 行，避免不完整分页 |

字段映射：

- `ts_code/code` 先通过静态 universe 映射为 `instrument_id`；无法映射的行隔离并使该 shard 失败，不临时插入 instrument。
- `trade_date` 从 `YYYYMMDD` 标准化为 canonical `DATE`；mirror 保持既有文本格式。
- OHLC、`pre_close`、`change`、`vol`、`amount` 原值写入，不跨市场换算币种/成交量单位。
- HK `pct_chg` 直接映射；US `pct_change` 映射到 canonical `pct_chg`，mirror 保留 `pct_change`；US `vwap` 写 canonical/mirror，HK `vwap` 为 `NULL`。
- canonical 幂等键为 `(instrument_id,trade_date)`；两个 mirror 均为 `(ts_code,trade_date)`。

水位使用 `hk_daily::HK::ALL::tushare` 和 `us_daily::US::<code>::tushare`。HK 每 5 个交易日形成一个 bgjob shard、逐日提交；US 每 100 个标的一个 shard、逐标的提交。任何数据源切换都必须使用独立 `source` 与 watermark，不能让 Yahoo/Google 成功替代 Tushare 水位。

既有 mirror 到 2026-09-01 而 canonical 落后，dry-run 应先计算：

1. mirror 与 canonical 的键差、字段差；
2. US mirror 中 `source=tushare` 的可信键（若生产结构已含来源列）；
3. 可从可信 mirror 幂等晋升到 canonical 的行数；
4. 剩余必须向 Tushare 拉取的标的/日期。

HK mirror 按现有定义由 `hk_daily` 产生，可以作为 canonical 补齐候选，但正式晋升也必须走同样字段校验和短事务。US 来源元数据缺失或不是 tushare 的行只用于对账，不参与本次 Tushare 口径的零调用晋升。调用次数表仍保留最坏情况，不依赖这项优化。

## 5. 分批、调用量和预计耗时

### 5.1 逻辑批次

| 优先级 | market × 数据集 | 标的/日期量 | 最坏调用数 | 基准安全速率 | 纯等待时间估算 | 主要落库量估算 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| P0.1 | HK × 财务指标 | 2,783 只 | 2,783 | 100 次/分钟（Tushare 全局） | 约 0.5 小时 | 最多约 11,132 个报告期键 |
| P0.2 | HK × 三大表 | 2,783 只 × 3 | 8,349 | 100 次/分钟 | 约 1.4 小时 | 约 33,396 个聚合报表键，原始 item 更多 |
| P0.3 | US × 财务指标 | 26,662 只 | 26,662 | 100 次/分钟 | 约 4.4 小时 | 理论最多约 106,648 个报告期键，实际受接口覆盖范围限制 |
| P0.4 | US × 三大表 | 26,662 只 × 3 | 79,986 | 100 次/分钟 | 约 13.3 小时 | 理论约 319,944 个聚合报表键，实际受接口覆盖范围限制 |
| P1.1 | SZ/SH/BJ × 复权因子 | 约 250 个共享交易日响应 | 约 250 + 缺洞重试 | 60 次/分钟 | API 约 4 分钟，含写入建议预留 0.5~1 小时 | SZ 约 78 万、SH 约 62.5 万、BJ 约 8.5 万行 |
| P1.2 | HK × 复权因子 | 约 250 个交易日 | 约 250 | 20 次/分钟 | 约 12.5 分钟（含写入建议预留 0.5~1 小时） | 约 69.6 万行 |
| P1.3 | US × 复权因子 | 26,662 只 | 26,662 | 30 次/分钟 | 约 14.8 小时 | 约 666.6 万行 |
| P2.1 | HK × 日线 | 约 250 个交易日 | 约 250 | 20 次/分钟 | 约 12.5 分钟（含写入建议预留 0.5~1 小时） | 约 69.6 万行 |
| P2.2 | US × 日线 | 26,662 只 | 26,662 | 30 次/分钟 | 约 14.8 小时 | 约 666.6 万行 |

说明：

- 财务总调用约 117,780 次，在 100 次/分钟且无失败时纯等待约 19.6 小时；仍必须作为有 cursor/heartbeat 的可恢复 bgjob 执行。
- 表中“纯等待时间”不含响应耗时、数据库写入、冷却、重试和人工门槛，排期至少再加 20%~50% 缓冲。
- 财务接口的有效覆盖尤其是 US 不等于 universe 数；“请求完成”和“有财务数据”必须分别统计。
- A 股三个市场是三个写入/水位批次，但共享同一个 `adj_factor(trade_date=...)` 上游响应，不能重复调用三次。

### 5.2 调度方式

1. dry-run：前台运行，固定小样本，不写数据库。
2. 试点：前台或受控 bgjob，单 worker，值守观察，试点写入完成后立即对账。
3. 全量：应用内 bgjob，按上表一个 `market × dataset` 建一个父 run，再拆 micro-shard；默认同一 Tushare token 只跑一个 API worker。
4. 定时日常任务和 backfill 共享全局 endpoint/token limiter。全量期间为日常更新预留配额，避免 backfill 抢占收盘任务。
5. 父 run 允许 `success/partial/failed/aborted`；有任何 `retryable_failed` 时不能标 success。失败清单进入下一次定向 repair run，不从头重扫已完成 shard。
6. 本方案不增加系统定时项；全量由一次性 bgjob 人工启动。后续日常增量是否纳入现有 scheduler 另行评审。

## 6. 安全频控与重试

官方文档多给单次行数上限，但未为所有财务接口给出可靠的每分钟频率。2026-09-02 使用最高权限 token 完成一次温和短突发探查：每接口固定 200ms 调度起始间隔、同参数 `ttl=0`、最多 10 次，遇限流立即停止。七个接口共调用 70 次，全部成功且未出现 429/频率错误。下表的“无频限实测下限”是 `成功数 / 该接口整轮墙钟时间`，只代表 10 次短突发，不等于长期配额上限：

| 接口 | 成功/尝试 | 限流 | 平均耗时 | 10 次短突发无频限实测下限 |
| --- | ---: | ---: | ---: | ---: |
| `hk_fina_indicator` | 10/10 | 0 | 384.6ms | 约 2.60 次/秒（156 次/分钟） |
| `us_fina_indicator` | 10/10 | 0 | 242.8ms | 约 4.02 次/秒（241 次/分钟） |
| `hk_daily` | 10/10 | 0 | 265.4ms | 约 3.66 次/秒（220 次/分钟） |
| `us_daily` | 10/10 | 0 | 186.7ms | 约 4.79 次/秒（287 次/分钟） |
| `hk_adjfactor` | 10/10 | 0 | 225.5ms | 约 4.43 次/秒（266 次/分钟） |
| `us_adjfactor` | 10/10 | 0 | 361.0ms | 约 2.77 次/秒（166 次/分钟） |
| `adj_factor` | 10/10 | 0 | 272.6ms | 约 3.57 次/秒（214 次/分钟） |

字段采样另调用 HK/US 四个财务接口各 1 次，因此本轮探查与字段核对合计 78 次，仍低于数百次边界。P0 财务试点随后以严格无突发的全局 20 次/分钟连续完成 280 次调用，0 次限流；这为财务持续安全值提供了比 10 次短突发更强的证据。修正后的安全频控为：

| 接口族 | dry-run/试点起步 | 全量基准上限 | 说明 |
| --- | ---: | ---: | --- |
| `hk_daily` | 10 次/分钟 | 20 次/分钟 | 最高权限下 10 次短突发无频限；取消旧 1 次/分钟假设，但全量仍只取实测下限的约 1/11 |
| `hk_adjfactor` | 10 次/分钟 | 20 次/分钟 | 最高权限下 10 次短突发无频限；全量先以 20 次/分钟单 worker 运行 |
| `us_daily`、`us_adjfactor` | 20 次/分钟 | 30 次/分钟 | 10 次短突发无频限；全量仍保留原 30 次/分钟上限，不继续追高 |
| `adj_factor` | 30 次/分钟 | 60 次/分钟 | 低于现有 500 次/分钟理论配置；按日全市场，没必要追求极限 |
| HK/US 四个财务接口 | 全局 20 次/分钟 | 全局 100 次/分钟 | 试点 20 次/分钟 0 限流；短突发实测下限 156~241 次/分钟。全量使用跨进程/worker/token 的 0.6 秒无突发总闸，429 后按 100→50→20 自动降速并指数退避，冷却后逐级恢复 |

限频器必须是 token + endpoint 维度的单例，而不是进程内每 worker 各算一份。429/“频率超限”处理：

- 首次触发立即停止该 endpoint 新请求，优先遵守 `Retry-After`；没有时按 60、120、240、480 秒并带 10%~20% jitter 退避，最多 5 次。
- 10 分钟内累计 3 次频限，将该 endpoint 速率减半并冷却 30 分钟；仍频限则将父 run 标为 partial/failed，保留 checkpoint，等待人工重新启动。
- 网络超时可以有限重试；权限不足、参数错误等永久错误不做暴力重试，归类 `permanent_unsupported` 或 failed。
- 空响应不是 429，也不是自动成功。先判交易日/上市区间，再做一次小窗口或单期复核；不能证明为 expected empty 时不推进 watermark。

## 7. 三阶段执行门槛

以下门槛是后续执行的硬条件，不能跳过。

### Gate A：dry-run 校验

建议统一入口支持 `--dry-run --tushare-only --start 2025-09-02 --end 2026-09-02`；dry-run 可调用小样本 API，但数据库连接必须为只读，sink 必须被禁用并打印 would-write 摘要。

样本至少包括：

- HK 10 只：大盘、小盘、不同财政年结日、窗口内新上市、已退市/预期空各至少 1 只；
- US 20 只：NAS/NYS/OTC、带点/横杠等特殊 ticker、窗口内新上市、退市/接口未覆盖各至少 1 只；
- A 股复权因子各取 SZ/SH/BJ 2 个交易日；HK/US 日线与因子各取 2 个交易日或 5 个标的。

通过标准：

1. 生产连接配置只读检查通过，且没有执行 INSERT/UPDATE/DELETE/DDL；
2. universe 数与冻结摘要可复现，代码到 `instrument_id` 映射无歧义；
3. 非空响应 100% 通过日期、数值有限性、业务键唯一性和字段映射；
4. 财务长表聚合前后 item 数可解释，重复 `ind_name` 不丢失；
5. 没有响应命中接口行数上限；如命中，季度拆分后完整且无重叠冲突；
6. 全部请求 429/频限为 0；任何权限错误都会阻断对应数据集进入试点；
7. 生成每数据集的预计 insert/update/no-op、空响应分类、预计调用数和耗时报告。

### Gate B：小批量试点

试点是第一次允许写入生产的阶段，但不属于本方案编制任务。建议规模：

- 财务：HK 20 只、US 50 只，四接口全跑；
- 复权：A 股 1 个交易日（一次响应分三市场）、HK 2 个交易日、US 50 只；
- 日线：HK 2 个交易日、US 50 只。

通过标准：

1. 每个 shard 的 canonical/mirror/watermark 在同一事务提交；故障注入验证失败不推进；
2. 重跑同一试点两次，业务键数不增长，关键字段一致，第二次只有 update/no-op；
3. canonical 与 mirror 键集合 100% 对齐（财务 indicator 比较映射字段；statement 比较聚合键、item 数/hash）；
4. 日线 OHLC 关系、日期范围和价格差异检查无 critical；复权因子为正且异常跳变均可由公司行动或源数据解释；
5. 无 429；空响应全部进入明确分类；retryable failure 为 0；
6. checkpoint 中断后可从最后已提交点续跑，不重复推进水位；
7. 试点 before-image/新增键 manifest 可用于精确恢复。

### Gate C：全量放行

只有 Gate A/B 均签字通过，且以下条件满足才启动全量：

- 只读 `SHOW CREATE TABLE`/`information_schema` 核实目标表、唯一键、US mirror 元数据列与本方案一致；不一致即停止，不在本轮临时 ALTER。
- Tushare 权限样本覆盖所有 13 个接口调用名，频限基线已记录。
- bgjob 的互斥锁、心跳、停止开关、cursor 恢复、日志脱敏、磁盘空间和运行时上限已验证。
- 每个父批次先放行 1 个 micro-shard，观察 30 分钟无告警，再继续该批次。
- 前一优先级达到 `retryable_failed=0` 且关键质量检查无 critical，才进入下一优先级；永久不覆盖的 US 财务标的有清单即可，不要求伪造 100% 行覆盖。

## 8. 优先级与里程碑

总体顺序采用“财务 → 复权因子 → 日线”，原因是财务缺口最大、权限升级价值最直接；复权因子决定收益率/复权价格正确性；日线 mirror 已相对新，canonical 滞后可在前两项后集中修复。

财务内部先 indicator 后三大表，以便先快速建立覆盖基线和 report_type/currency 映射，再安全聚合长表：

1. M0：实现统一 dry-run、静态 universe、严格 Tushare 源策略、watermark/checkpoint 和对账器；通过 Gate A。
2. M1：HK 财务 indicator → HK 三大表；通过 HK 试点与全量。
3. M2：US 财务 indicator → US 三大表分片；允许多日 bgjob，完成后输出 covered/empty/unsupported/failed 四类清单。
4. M3：A 股三市场复权因子 → HK 复权因子 → US 复权因子。
5. M4：HK 日线 → US 日线；先利用可信 mirror/canonical 差异报告缩小 Tushare 请求集，再补剩余缺口。
6. M5：全域对账与 repair run；连续缺口为 0、retryable failure 为 0 后归档 run 报告，后续日常增量另行上线评审。

如排期要求更快，可在 M2 的 US 财务多日任务期间穿插 M3 的 A 股复权，但只有在实测确认接口配额独立且仍由同一全局 token limiter 控制时才允许；默认仍串行。

## 9. 质量规则、风险与回滚

### 9.1 主要风险与控制

| 风险 | 控制措施 |
| --- | --- |
| 频限/429 或旧权限配置仍生效 | 从低速开始、token 级 limiter、指数退避、自动减半、保留 checkpoint；不暴力重试 |
| 接口返回空或 US 财务不覆盖全部标的 | 根据上市区间、交易日、二次小窗口复核分类；空不默认推进 completeness watermark；完成度按状态分类，不按有行率硬凑 100% |
| 单次结果被 200/5,000/6,000/10,000/15,000 截断 | 命中上限即失败；财务按 period/report_type 拆，HK/A 按缺失标的补，US 日线/因子从一开始逐标的 |
| canonical 与 mirror 不一致 | 同一事务双写；按 `core_instruments` join 比较键集合和映射字段；任一侧失败全 shard 回滚 |
| 水位错误导致跳洞 | 首轮固定开始日；不用全局 MAX；只有连续、已校验、已提交范围推进；失败/空/截断不推进 |
| 中断、进程重启或超时 | 每个交易日/标的为最小 checkpoint，父任务每个 micro-shard 心跳；恢复时重放未提交 shard |
| 财务长表逐行覆盖同一报表键 | 先按报表键聚合完整 `items_json`，再一次 upsert；item 数/hash 进入质量检查 |
| HK/US 代码映射错误 | 只使用冻结的 `core_instruments` 映射；HK 补零并带 `.HK`，US 对上游去 `.US`；未知代码不自动建 instrument |
| 因子历史回刷 | 初次拉满一年；增量带 T-5 重叠；公司行动触发标的一年重拉；异常跳变不静默覆盖 |
| 既有表结构与代码声明漂移 | Gate C 前只读核对；不一致即阻断并单独提 schema 变更，不在 backfill 中执行 DDL |
| 与日常任务争抢配额/并发写 | bgjob `max_instances=1`、数据集互斥锁、全局 token limiter、预留收盘任务配额 |

### 9.2 回滚层级

1. **未提交 shard**：事务 `ROLLBACK`，watermark 保持原值，修复后幂等重跑。
2. **已提交但发现局部错误**：立即停止父 bgjob；使用试点/全量每 shard 保存的 before-image 与新增键 manifest，恢复被更新行，并只删除经 manifest 证明由该 run 新增的键；同时恢复该 key 的旧 watermark。任何 DELETE/恢复操作必须另行人工审批。
3. **源数据整体错误**：优先用修正后的 Tushare 结果对相同业务键再次 upsert；若无法确认正确源，使用 MySQL 备份/binlog 做精确时间点或键级恢复，不做整表 truncate/delete。
4. **mirror 与 canonical 单侧异常**：暂停读路径切换；以 before-image 或同一已验证 payload 重建异常侧，完成键/字段对账后再恢复任务。

每个 shard 的回滚产物应包含 run/shard ID、universe hash、目标表、业务键、写前是否存在、写前值 hash/内容、写后 payload hash、旧/新 watermark。产物必须脱敏，不包含 Tushare token、数据库口令或 `/etc/fin-data-prod.env` 内容。

## 10. 完成定义

某个 `market × dataset` 只有同时满足以下条件才算完成：

- 固定一年窗口内所有 universe 项均有终态：written/no-op、verified_empty、permanent_unsupported；不存在 retryable_failed/unknown；
- 所有非空数据均通过业务键、范围、数值、去重和截断检查；
- canonical/mirror 的预期映射键与字段对账通过；三大表的聚合 item 数/hash 对账通过；
- watermark 只覆盖已验证并提交的连续范围，失败项未越过；
- 同批重跑幂等，checkpoint 恢复验证通过；
- 输出调用数、成功/空/不支持/失败数、写入键数、耗时、频限事件和 repair 清单；
- 未执行任何 DDL、未修改 root crontab，且 backfill 代码上线/提交属于单独审批事项。

## 11. 2026-09-02 第一阶段实施记录

### 11.1 实现与测试

- 新增 `sync/tushare_financial_backfill.py`：复用 `core/db_connection.py` 的生产连接硬闸/连接池和 `sync/watermark.py`；支持 `dry-run`、受 HK≤20/US≤50 硬上限保护的 `pilot`、显式二次确认的 `full` 三种模式。
- 全部财务接口共享 `FixedIntervalLimiter`，20 次/分钟时严格保持至少 3 秒起始间隔，不允许首次突发或多 endpoint 各算一份配额；识别限流后立即中止剩余调用。
- indicator 确定性去重并双写对应 mirror 与 `fundamental_fina_indicator`；三大表按 `(instrument_id,report_type,end_date,statement_type)` 聚合后写 `fundamental_financial_statement`，冲突科目值完整记录进 `items_json.conflicts`。
- 每个 endpoint 在一个短事务中完成全部 upsert 和对应 watermark；空、失败、映射冲突、疑似截断和水位写入异常均不提交、不推进。
- 新增 `tests/test_tushare_financial_backfill.py` 7 个 mock 测试，覆盖 HK/US 映射、长表冲突记录、indicator/statement 幂等、水位失败整批回滚、空响应不打开 sink、频控参数及 429 立即中止。
- 质量门：新增定向测试 `7 passed`；Ruff check 与 format-check 通过；全量 `tests/ -q` 为 `570 passed, 3 failed`，3 个失败与实施前已知基线一致（ETF 增量窗口 1 个、测试 SQLite 缺 `ths_flash` 2 个）。

### 11.2 dry-run（不写库）

样本为 HK `00700.HK/00005.HK/09988.HK` 与 US `AAPL/MSFT/NVDA`，窗口 `2025-09-02 ~ 2026-09-02`，财务全局 20 次/分钟：

| market | 标的 | 调用成功 | 原始行 | would-write mirror | would-write canonical |
| --- | ---: | ---: | ---: | ---: | ---: |
| HK | 3 | 12/12 | 1,097 | 12 | 46 |
| US | 3 | 12/12 | 1,029 | 11 | 47 |
| 合计 | 6 | 24/24 | 2,126 | 23 | 93 |

结果：0 限流、0 空响应、0 映射错误；输出包含每批 mirror/canonical 完整业务键；`watermarks_advanced=0`，确认 dry-run 没有写库。

### 11.3 HK 20 + US 50 生产小批量试点

试点按显式固定清单选取 20 只 HK 大盘股与 50 只 US 大盘股，四接口串行、全局 20 次/分钟，并在每个成功 endpoint 提交后使用同一已验证 payload 立即重放一次：

| market | 标的 | 成功 endpoint | 原始行 | mirror 逻辑 upsert | canonical 逻辑 upsert |
| --- | ---: | ---: | ---: | ---: | ---: |
| HK | 20 | 80/80 | 6,546 | 69 | 264 |
| US | 50 | 196/200 | 17,274 | 189 | 759 |
| 合计 | 70 | 276/280 | 23,820 | 258 | 1,023 |

- 完整 70 标的运行开始前已先写入并验收 `00700.HK` canary（新增 mirror 1 键、canonical 13 键）；随后 70 标的运行新增 mirror 252 键、canonical 1,005 键。因此相对 canary 前的初始基线，试点净新增 mirror 253 键、canonical 1,018 键；成功 payload 重放新增键总计 0。
- 失败清单只有 `BRK.B`：`us_fina_indicator/us_income/us_balancesheet/us_cashflow` 均返回空；4 项均记录为 `empty_or_truncated`，没有写入且对应水位不存在。
- 276 个成功 endpoint 均将独立 watermark 推进到 `2026-09-02`；生产只读复核显示预期 258 个 mirror indicator 键、258 个 canonical indicator 键、765 个 canonical statement 键和 276 个 watermark 缺失均为 0。
- 765 个试点 statement 的 `items_json` 全部通过 `JSON_VALID`；HK/US indicator 的毛利率、净利润同比关键映射对账不一致均为 0；全程无 429、无写入错误、无映射冲突。

本记录不构成全量放行。全量仍须另行确认 cursor/互斥锁/心跳/停止开关、失败修复策略和运行窗口，再以单独 bgjob 启动。

### 11.4 P0 全量上线前收尾（2026-09-02）

- `tushare_financial_backfill` 已注册到 jobs handler；JobContext 在每个 endpoint/等待窗口更新 heartbeat，并在 micro-shard 边界保存 cursor，pause/cancel 为协作式停止。父阶段固定为 HK indicator → HK statements → US indicator → US statements，每个 micro-shard 100 标的。
- `jobs/tushare_global_limiter.py` 使用主机共享状态文件和 `flock` 预约严格无突发时隙，应用 jobs 日常 Tushare 请求与财务回补共用 100 次/分钟总预算。429 不再硬中断父任务：遵守 `Retry-After`，否则 60/120/240/480 秒指数退避；速率按 100→50→20 降级，默认冷却 30 分钟后按 20→50→100 恢复，事件进入 job 日志和 shard report。
- BRK.B 只读复核：`us_basic(ts_code=BRK.B)` 能返回“伯克希尔哈撒韦-B”，`BRK-B`/`BRK/B` 均不是 Tushare 基础代码；同窗口 `us_fina_indicator` 对三种写法均为空，而 AAPL 对照返回 4 期。因此定性为上游财务不覆盖，不做别名修复，四接口均记 `permanent_unsupported` 且不推进水位。
- 每个准备提交的 endpoint 先 fsync JSONL manifest，包含 before-image、显式新增键、写后 hash 和旧/新 watermark hash；提交后追加 committed marker。`scripts/repair_tushare_financial_manifest.py` 默认只生成定向 repair 计划，只有 `--apply --confirm REPAIR` 才会按提交逆序、校验 after hash 后恢复旧行或删除 manifest 证明的新键，并恢复精确 watermark；不做整表删除。
- 全量入口为 `scripts/run_tushare_financial_full.sh`。脚本只顺序执行四个 CLI full 父阶段，不包含 nohup、`&` 或任何后台化动作；bgjob 包装和最终启动由操作方执行。
