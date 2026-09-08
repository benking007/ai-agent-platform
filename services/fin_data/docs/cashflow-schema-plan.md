# `cash_cow_real` 现金流结构化方案

- 文档版本：v1.1（2026-09-09，跨文档容量口径确认）
- 评估日期：2026-09-09
- 仓库基线：`main@27a65f7e2b9f453bcc4bbad71c99d73e36c9c459`
- 数据快照：2026-09-09 生产库只读事务；计数会随财务回填继续变化
- 目标：为当前 `cash_cow_real` 所需的 `free_cash_flow@ttm > 0` 提供可复算、可审计的绝对额字段
- 边界：本次只读代码/数据库并产出本文档；未改代码、未写业务库、未调用 Tushare 拉数、未创建任务、未提交或推送、未重启服务

## 1. 结论

推荐 P0 **扩展现有 `fundamental_financial_statement`，不新建现金流明细表**：

1. 新增 `c_pay_acq_const_fiolta DECIMAL(24,4) NULL`，一对一保存 Tushare `cashflow.c_pay_acq_const_fiolta`（购建固定资产、无形资产和其他长期资产支付的现金）。
2. 新增 `free_cashflow DECIMAL(24,4) NULL`，一对一保存 Tushare `cashflow.free_cashflow`，但只用于源值留档和质量对照，**不作为**本项目 `free_cash_flow@ttm` 的计算输入。
3. 复用现有 `n_cashflow_act`、`end_date`、`report_type`、`ann_date`、`currency`；其中 A 股 canonical `ann_date` 的目标契约固定为 `COALESCE(f_ann_date, ann_date)`，即数据实际可用日。版本化回填已这样映射，旧读穿链路需修正优先级。
4. P0 只支持 A 股沪深北、`statement_type='cf' AND report_type='1'` 的合并累计报表。禁止把累计半年报/三季报直接相加，也禁止用投资现金流净额代替资本开支。
5. `FCF_TTM = 经营现金流净额 TTM - 资本开支 TTM`。TTM 在查询/执行层按累计报表差分计算，不在报表表中持久化一个会随披露和 `as_of` 改变的 `fcf_ttm` 列。

当前数据已经足以优先做本地 JSON 提升：A 股现金流 293,225 行中，`items_json.selected.c_pay_acq_const_fiolta` 非空 291,200 行；以 2026-09-09 为 `as_of`，5,569 个有现金流记录的 A 股标的中，5,568 个具备计算最新 TTM 所需的经营现金流与资本开支组件。无需为了 P0 历史结构化先重拉全部上游数据。

本方案只解除当前 preset 的 `free_cash_flow@ttm` 数据阻塞，不代表恢复了“现金牛”更完整的业务定义。仓库现有迁移文档还要求连续三年现金流质量、净利润条件和最近季度同比；这些不在本方案范围。

## 2. 现状与缺口

### 2.1 线上 schema

`fundamental_financial_statement` 是三大报表共用长表，唯一键为：

```text
(instrument_id, report_type, end_date, statement_type)
```

现金流已结构化的绝对额只有：

| 列 | 含义 | P0 用途 |
| --- | --- | --- |
| `n_cashflow_act` | 经营活动产生的现金流量净额 | FCF 的经营现金流组件 |
| `n_cashflow_inv_act` | 投资活动产生的现金流量净额 | 只做报表核验，不能当 CapEx |
| `n_cash_flows_fnc_act` | 筹资活动产生的现金流量净额 | 只做报表核验 |

表中还有 `end_date`、`ann_date`、`report_type`、`comp_type`、`currency`、`items_json`、`cached_at`。静态 DDL 可见 `migrations/20260901_financial_local.sql:17-44`；线上 `SHOW COLUMNS` 与这组三个现金流净额列一致。

需要修正的语义文档债务：`migrations/phase2_schema.sql:14` 把 `report_type` 注释成 `Q1/H1/Q3/年报`，但 A 股采集实际保存的是 Tushare 报表类型代码。当前 A 股现金流线上数据全部为 `report_type='1'`，即官方所称最新合并报表；季度阶段由 `end_date` 判断，不能按旧注释解释该列。

`fundamental_fina_indicator` 保存的是报告期财务指标，其中现金流相关列为：

- `ocfps`：每股经营活动现金流净额；
- `cfps`：每股现金流量净额；
- `fcff`：Tushare 企业自由现金流量指标。

它没有经营现金流、资本开支的绝对额构成，且唯一键只有 `(instrument_id, end_date)`。执行器当前读取这里的 `fcff`，但同时静态拒绝 `free_cash_flow@ttm`，原因正是无法用构成字段生成 TTM（`services/screen_executor.py:891-909,1003-1009,1679-1692`）。

### 2.2 2026-09-09 只读覆盖快照

| 指标 | 当前值 |
| --- | ---: |
| `fundamental_financial_statement` 精确总行数 | 1,003,391 |
| 其中 `statement_type='cf'` | 315,500 |
| CF 标的数 / 报告期范围 | 13,263 / 1998-06-30～2026-08-02 |
| CF 中 `n_cashflow_act` 非空 | 315,485 |
| CF 中 `n_cashflow_inv_act` 非空 | 309,693 |
| CF 中 `n_cash_flows_fnc_act` 非空 | 302,891 |
| A 股 CF 行数 / 标的数 | 293,225 / 5,569 |
| A 股 CF 中 `n_cashflow_act` 非空 | 293,212 |
| A 股 JSON 中 CapEx 非空 | 291,200 |
| A 股 JSON 中上游 `free_cashflow` 非空 | 277,267 |
| `fundamental_fina_indicator` 行数 / 标的数 | 353,821 / 13,301 |
| indicator 中 `fcff` / `ocfps` / `cfps` 非空 | 292,582 / 314,432 / 309,390 |

**v1.1 旧口径更正：**任务输入曾引用的“资本开支/freecashflow 原始 JSON 各 42 行”不是当前库的有效容量基线，仅在此作为已废止口径留痕。近期 A 股回填写入的 JSON 外层为 `schema_version/source/endpoint/raw_count/selected`，真实字段位于 `$.selected.*`；本次快照中 A 股根路径 `$.c_pay_acq_const_fiolta`、`$.free_cashflow` 均为 0 行，而 `$.selected.c_pay_acq_const_fiolta`、`$.selected.free_cashflow` 分别有 291,200、277,267 个非空值。旧数字可能来自回填前快照或旧根路径查询，不能据此决定是否重拉历史；其它现行方案引用 CapEx 容量时统一使用 **291,200 行**。

HK/US 的 JSON 又是另一种形态：外层为 `items`，内部以中文科目名保存，例如 HK 的“购建固定资产”“购建无形资产及其他资产”、US 的“购买固定资产”。P0 不推断这些科目是否可无损合并，新增两列对 HK/US 暂留空。

### 2.3 现采集链路

当前有两条写入路径，二者都已拿到上游完整 cashflow 行，却只提升三个现金流净额：

1. 版本化回填：`sync/tushare_financial_backfill.py`
   - `a_cashflow -> cashflow`，按单股公告日期窗口拉取；请求未显式传 `fields`，因此当前默认响应已含 CapEx、`free_cashflow` 等字段（`117-122,1795-1823`）。
   - A 股按 `(end_date, report_type)` 聚合，优先 `update_flag=1` 和较晚实际公告日；`ann_date` 映射为 `f_ann_date` 优先（`971-1023`）。
   - `_normalize_a_statements` 只映射到 `n_cashflow_act/n_cashflow_inv_act/n_cash_flows_fnc_act`，其余完整原行进入 `items_json.selected`（`1055-1067`）。
   - `sync/canonical_sink.py` 的 `_STATEMENT_COLUMNS` 同样只含上述三个净额，且 statement sink 设置 `include_lineage=False`。
2. 路由读穿/旧增量：`crawl/crawl_financial_statement.py` + `routes/tushare_fina_routes.py`
   - `_normalise_statement` 只映射三个净额，完整原行保存为 `items_json`（`crawl/crawl_financial_statement.py:190-231`）。
   - 该 normalizer 当前使用 `_pick(row, "ann_date", "f_ann_date")`，优先级与版本化回填相反；若两日期不同，会削弱目标的实际可用日契约。
   - `/fina/cashflow` 本地未命中后调用上游，再通过 `_mirror_statement` 落表（`routes/tushare_fina_routes.py:349-356,441-484`）。
   - 这条路径允许调用方传任意 `fields` 或 `is_calc`，而 upsert 会更新所有非键列；若响应是字段子集或计算报表，存在用 `NULL`/不同口径覆盖完整 canonical 行的风险。

版本化 `tushare_financial_backfill` 已有全局/端点限流、截断拆窗、watermark、manifest 和 fail-closed 能力，应作为后续正式采集主路径。日常 financial 定义目前仍是 `registered_only/readiness=blocked`，阻塞原因是 `SOURCE_COMMANDS` 尚无 daily statement command（`jobs/sync_definitions.py:207-225`）；仅完成 schema 和历史提升，仍不能保证以后每个披露日自动更新。

### 2.4 Tushare cashflow 字段

Tushare 官方 [现金流量表接口](https://tushare.pro/document/2?doc_id=44) 当前说明：标准 `cashflow` 按单股取历史，至少 2,000 积分；按报告期取全市场可用参数相同的 `cashflow_vip`，需要 5,000 积分。与本方案直接相关的输出如下：

| 字段 | 官方含义 | 本方案处理 |
| --- | --- | --- |
| `ann_date` | 公告日期 | 原始保留 |
| `f_ann_date` | 实际公告日期 | canonical 可用日，优先于 `ann_date` |
| `end_date` | 报告期 | TTM 期序 |
| `report_type` | 报表类型 | A 股 P0 只取 `1` 最新合并报表 |
| `end_type` | 报告期类型 | JSON 保留；可作 Q1/H1/Q3/FY 校验 |
| `comp_type` | 公司类型 | 沿用现列 |
| `n_cashflow_act` | 经营活动产生的现金流量净额 | 已结构化，TTM 输入 |
| `c_pay_acq_const_fiolta` | 购建固定资产、无形资产和其他长期资产支付的现金 | 新增结构化列，CapEx 输入 |
| `n_cashflow_inv_act` | 投资活动产生的现金流量净额 | 已结构化，仅核验 |
| `n_cash_flows_fnc_act` | 筹资活动产生的现金流量净额 | 已结构化，仅核验 |
| `free_cashflow` | 企业自由现金流量 | 新增结构化列，仅对照 |
| `update_flag` | 更新标志，`1` 为最新 | 保持现有去重优先规则并留在 JSON |

官方报表类型中，`1` 是最新合并报表，`2` 是单季合并报表。当前线上 A 股 CF 293,225 行全部为 `report_type='1'`；这批中间期流量值按累计口径处理。若未来采入 `2/3/6-12` 等其他口径，必须隔离，不能进入 P0 TTM。

## 3. 目标 schema

### 3.1 P0：扩展既有表

建议的未来 DDL 形态如下，仅为设计，不在本次执行：

```sql
ALTER TABLE fundamental_financial_statement
  ADD COLUMN c_pay_acq_const_fiolta DECIMAL(24,4) NULL
    COMMENT 'Tushare cashflow: 购建固定资产、无形资产和其他长期资产支付的现金；现金流出按上游正数保存',
  ADD COLUMN free_cashflow DECIMAL(24,4) NULL
    COMMENT 'Tushare cashflow 企业自由现金流量源值；不等于本项目 CFO-CapEx FCF_TTM';
```

选择扩表而不是新表的原因：

- OCF、CapEx、报告期、公告日和币种来自同一 cashflow 报表行，放在同一唯一键下不会引入额外 join 或双份去重规则；
- 现有两条 normalizer 和 canonical sink 都只需扩展列映射；
- 历史绝大多数 CapEx 已在同一行的 JSON 中，可原地、分批提升；
- `items_json` 继续保留原始依据，新列是查询投影，不替代原始载荷。

不新增持久化 `fcf_ttm`：TTM 是依赖 `as_of`、公告可见性和报告期组合的派生值。把它固化在单期报表行会产生刷新顺序、修订失效和历史时点歧义。如果日后性能需要，可单独建带 `as_of_date/formula_version/component_periods` 的因子快照表，而不是污染源报表表。

`end_type`、`update_flag` 继续保留在 `items_json` 即可满足 P0。若后续要跨市场或支持单季报表，可再结构化为 `end_type` 和 `period_scope(YTD/SINGLE_QUARTER/UNKNOWN)`；不要在本轮为了未来可能性扩大 DDL。

### 3.2 字段契约

- 适用市场：P0 仅 `core_instruments.market IN ('SH','SZ','BJ')`。
- 适用报表：`statement_type='cf' AND report_type='1'`。
- 金额：沿用 Tushare 原值与 `currency`，A 股预期为 CNY/元；不做万元换算后入库。API 按谓词 unit 在最终比较前换算。
- CapEx 符号：按上游“支付的现金”正数保存，公式中做减法。遇到负值不自动 `ABS`，标记质量异常并使该行不可用于生产筛选，避免掩盖源数据/重述问题。
- 空值：不以 0 填充。OCF 或 CapEx 任一构成缺失，`free_cash_flow@ttm` 必须返回 missing/drop。
- `ann_date`：A 股 canonical 语义固定为 `COALESCE(f_ann_date, ann_date)`，查询必须满足每个参与计算的报告行 `ann_date <= :as_of`；`cached_at/fetched_at` 不能代替披露日。
- `report_type`：保留上游原码，不再把它描述成季度名。季度阶段由规范季度末 `end_date` 判定，并用 JSON 中 `end_type` 交叉校验。

### 3.3 精确点时限制与 P1 选项

当前唯一键不含公告日，normalizer 还会在同一 `(end_date, report_type)` 内只保留一条优选版本。因此现表是“当前最佳版本快照”，不是完整修订历史。

P0 对实时/当前 `as_of` 可安全使用：所有参与行都加 `ann_date <= :as_of`；若较晚修订覆盖了旧版本，历史 `as_of` 查询宁可返回 missing，也不能回填未来版本。这是 fail-closed，但不是完整的历史回测能力。

如果后续要求精确历史点时回放，应另建 revision 表，不要改现表唯一键破坏现有读写：

```text
fundamental_cashflow_revision
  instrument_id, end_date, report_type, available_date,
  n_cashflow_act, c_pay_acq_const_fiolta, free_cashflow,
  currency, update_flag, source, fetched_at, raw_hash, raw_json
UNIQUE(source, instrument_id, end_date, report_type, available_date, raw_hash)
```

采集时按实际公告版本 append，而不是覆盖。该 P1 需要重新评估上游是否完整返回旧修订、历史可得性与存储量，不是启用当前 live preset 的前置条件。

## 4. FCF_TTM 口径

### 4.1 定义

本项目用于筛选的指标定义为简化自由现金流：

```text
OCF_TTM   = 经营活动产生的现金流量净额 TTM
CapEx_TTM = 购建固定资产、无形资产和其他长期资产支付的现金 TTM
FCF_TTM   = OCF_TTM - CapEx_TTM
```

`c_pay_acq_const_fiolta` 是标准资本开支代理，刻意不包含投资支付现金、收购子公司现金等。不得用 `-n_cashflow_inv_act` 代替 CapEx，因为投资净现金流同时包含投资收回、处置资产、金融投资和并购等项目。

### 4.2 累计报表转 TTM

A 股 `report_type='1'` 的流量值按年初至报告期末累计。对任一流量字段 `X`（分别计算 OCF 和 CapEx）：

```text
若最新可见报告为年报：
  X_TTM = X(本年 FY)

若最新可见报告为 Q1/H1/Q3：
  X_TTM = X(本年累计期)
        + X(上年 FY)
        - X(上年同累计期)
```

该式等价于先把累计值差分为四个单季值再求和。示例：最新是 2026H1，则 `X_TTM = X_2026H1 + X_2025FY - X_2025H1`。

严禁：

- `Q1 + H1 + Q3 + FY`，这会重复累计；
- 把 `report_type='2'` 的单季值与 `report_type='1'` 的累计值混算；
- 缺上年同季度时把缺值当 0；
- OCF 与 CapEx 使用不同的版本、币种或报告期集合。

### 4.3 as-of 选择规则

对每个标的独立执行：

1. 从 A 股 `cf/report_type=1` 中筛选 `ann_date <= :as_of`。
2. 选 `end_date` 最大的规范季度末作为最新报告；不能用全市场统一季度，因为披露进度不同。
3. 年报只需当前 FY；中间期同时取上年 FY 和上年同季度。三行都必须在各自 `ann_date <= :as_of` 时可见。
4. 每行 OCF、CapEx、币种必须齐全且一致；否则 missing/drop，并在 coverage receipt 记录缺哪个组件/报告期。
5. 仅在公式成功后做 `yuan`/`wan_yuan` 单位换算并应用比较符。

当前只读样本按上述三报告快捷式检查：截至 2026-09-09，5,569 个 A 股标的中 5,568 个具备最新 TTM 所需全部组件。该数字是 schema 上线前基于 JSON 的预估，不是未来 SLA。

### 4.4 与 `free_cashflow` / `fcff` 的关系

三者必须分开：

| 名称 | 来源/定义 | 用法 |
| --- | --- | --- |
| `FCF_TTM` / `free_cash_flow@ttm` | 本项目计算：`OCF_TTM - CapEx_TTM` | `cash_cow_real` 当前谓词输入 |
| `fundamental_financial_statement.free_cashflow` | Tushare cashflow 的“企业自由现金流量”源值 | 留档和异常对照，不替代计算值 |
| `fundamental_fina_indicator.fcff` | Tushare fina_indicator 的企业自由现金流量报告期指标 | 保持原义，不回填成 `FCF_TTM`，不参与 TTM 拼接 |

线上 A 股年报中，83,830 行同时具有 OCF、CapEx 和上游 `free_cashflow`，按 `max(1 元, |source|×1e-6)` 容差比较，`OCF-CapEx` 与上游 `free_cashflow` 相等的行数为 0。这证明二者不是可互换字段。`fcff`、`ocfps`、`cfps` 同样不能反推本方案所需绝对额：前者定义不同，后两者还涉及报告期股本和复权语义。

## 5. 采集与回填扩展

### 5.1 上游请求契约

cashflow 内部采集无论调用方是否请求字段子集，都应确保至少取得：

```text
ts_code, ann_date, f_ann_date, end_date, report_type, end_type,
comp_type, update_flag, n_cashflow_act, c_pay_acq_const_fiolta,
free_cashflow, n_cashflow_inv_act, n_cash_flows_fnc_act
```

若使用 `fields` 降低传输量，应由内部采集器固定这组字段，不接受外部投影削减。API 对外仍可在完整抓取/本地保存之后投影响应。

### 5.2 映射改动点（未来实施）

1. DDL：给 `fundamental_financial_statement` 增加两列；先在目标 MySQL 版本验证 `ALGORITHM=INSTANT` 能力，不能 instant 时安排维护窗口。
2. `sync/tushare_financial_backfill.py`：
   - A 股 `_normalize_a_statements` 映射 `c_pay_acq_const_fiolta`、`free_cashflow`；
   - `_STATEMENT_COLUMNS` 的真正定义在 `sync/canonical_sink.py`，两处测试 fixture 同步；
   - HK/US P0 不做含义不确定的中文别名合并，写 `NULL`。
3. `crawl/crawl_financial_statement.py`：扩展 `STATEMENT_DB_COLUMNS` 与 `_normalise_statement`；只对 `api_name='cashflow'` 写值，其他报表保持空；同时把公告日映射改为 `f_ann_date` 优先，与版本化回填统一。
4. `routes/tushare_fina_routes.py` 读穿保护：
   - `fields` 子集必须与内部必需字段取并集后再抓取，或字段不全时禁止 write-through；
   - `is_calc` 非空的响应不要覆盖默认口径 canonical 行，除非单独建模计算口径；
   - upsert 不应让部分响应以 `NULL` 擦除已有完整字段。
5. `services/screen_executor.py`：改从现金流表加载必要报告期，按第 4 节计算；只有所有组件齐全才把谓词标为 executed。不要继续把 indicator 的单期 `fcff` 当 TTM。
6. 日常增量：解除 `jobs/sync_definitions.py` 的 financial blocker，复用版本化 job 的 limiter/watermark/manifest，并为修订留公告日重叠窗口。仅靠 on-demand 路由不能保证全市场 freshness。

### 5.3 历史结构化回填

P0 推荐两阶段，均需未来另行审批，本次未执行：

1. **本地 JSON 提升优先**
   - 只处理 A 股、`statement_type='cf' AND report_type='1'`；
   - 新版 JSON 从 `$.selected.c_pay_acq_const_fiolta/free_cashflow` 提取；如确有旧版根路径，建立显式 schema-version/path 分支，禁止用模糊字符串搜索；
   - 按主键/`id` 小批量更新，记录 run manifest、处理/命中/空值/异常计数和 before-image；
   - 预计候选 293,225 行，可填 CapEx 291,200 行、源 `free_cashflow` 277,267 行。缺值保持空。
2. **上游补洞而非无差别全量重拉**
   - 对 JSON 缺字段、解析异常或抽样不一致的键按标的/公告窗口重拉；
   - 使用现有 per-symbol 截断拆窗、100 次/分钟全局上限、25 次/分钟端点上限和 fail-closed；
   - 命中 `ROW_LIMITS['a_cashflow']=100` 时必须继续拆窗，不能把 100 行当完整结果；
   - 新 mapping 上线后，旧 watermark 会让 `resume` 跳过已完成区间，结构化迁移必须使用独立 migration manifest/cursor，不能误以为重启原任务会自动补列。

当前历史范围已经覆盖 1998-06-30～2026-06-30 的 A 股 cashflow。为启用“最新 TTM”，最低只需每股最新中间期、上年年报、上年同季度；为后续历史筛选/回测，可提升已有全历史 JSON，但在 P1 revision 表完成前不得宣称严格 point-in-time 回测可用。

### 5.4 灰度顺序

1. DDL 能力探测与测试库迁移；不改数据。
2. normalizer/sink 双路径映射和单元测试先上线，使新增数据开始结构化。
3. 从 20～50 个标的做本地 JSON 提升试跑，覆盖沪/深/北、工商业/金融业、年报/中间期、空值和负值。
4. 分批提升 293,225 个 A 股 CF 候选行；低峰执行并监控 RDS redo/binlog、复制延迟、锁等待和连接池。
5. 只读验收通过后，再切换 `free_cash_flow@ttm` 加载器；先内部/小流量 canary，再解除静态 unsupported。
6. 日常 financial job 连续稳定运行至少一个披露周期后，才把 freshness 计入正式 SLA。

## 6. 校验与验收口径

### 6.1 schema/映射验收

- 新列类型、注释、NULL 规则与设计一致；唯一键和原始 JSON 不变。
- A 股每个非空新列与对应 JSON 精确数值一致，允许的差异只有 DECIMAL 精度舍入。
- `n_cashflow_act` 与 JSON 原字段一致；新增映射不得改写已有三个现金流净额。
- 报表类型分布单独审计：P0 生产计算只允许 `report_type='1'`，其他类型出现时 fail closed。
- 重跑幂等；partial fields、`is_calc` 和空响应不能擦除已有完整行。

### 6.2 TTM 算术验收

- 最新为 FY：`FCF_TTM = FY_OCF - FY_CapEx`。
- 最新为中间期：分别验证 `本年累计 + 上年 FY - 上年同期累计`，再做 OCF-CapEx。
- 抽样把累计值还原为单季并求四季和，必须与快捷式在 DECIMAL 容差内一致。
- 所有参与行满足 `ann_date <= as_of`；故意把 `as_of` 设在公告日前，结果必须 missing，不得回看未来。
- 缺任何一期/字段、币种冲突、非规范季度末、CapEx 异常负值都必须 missing/drop，并进入结构化 coverage reason。
- 禁止把 source `free_cashflow` 或 indicator `fcff` 与计算值强制对齐；仅输出差异分布用于监控。

### 6.3 上线门槛

- 本地提升总数、非空数、异常数与 manifest 对齐，无未知 JSON schema。
- 以固定 `as_of=2026-09-09` 回放时，预期接近本次只读基线的 5,568/5,569 个 A 股标的具备 TTM 构成；差异必须逐键解释，不能只看总数。
- 任取至少 30 个标的，与 Tushare 原响应逐字段对照 OCF、CapEx、公告日、报告期和币种。
- 对年报、Q1、H1、Q3 各做正/负 FCF、缺字段、迟披露、修订和退市样本测试。
- 执行器返回的 `data_as_of` 和组件报告期可审计；全 unsupported 测试改为可执行后，missing 语义仍保持 fail-closed。

## 7. 工作量

| 工作项 | 估算 | 说明 |
| --- | ---: | --- |
| DDL、两条 normalizer、canonical sink 与 fixture | 1～1.5 人日 | 含 partial-field/`is_calc` 防覆盖 |
| JSON 提升脚本、manifest、试跑与只读验收 | 1～1.5 人日 | 约 29.3 万候选行，不含生产审批等待 |
| TTM 查询/执行器、coverage receipt、单元/集成测试 | 1～1.5 人日 | 含 FY/Q1/H1/Q3 与 as-of 用例 |
| daily financial 接线、灰度和监控 | 0.5～1.5 人日 | 当前 scheduler 定义仍 blocked |
| **P0 端到端** | **4～5.5 人日** | 建议拆成 schema/mapping、backfill、consumer 三个可回滚变更 |

生产执行时间不能等同开发工时。293,225 行本地提升的数据库窗口，需在 20～50 标的小样本后按实际 P50/P95 批次耗时、redo/binlog 和复制延迟估算；在未验证 `ALGORITHM=INSTANT` 与数据库负载前，不给出分钟级承诺。若追加精确 PIT revision 表与旧修订回补，另估 2～4 人日，并受上游历史修订可得性约束。

## 8. 主要风险与控制

| 风险 | 影响 | 控制 |
| --- | --- | --- |
| 把累计流量直接相加 | TTM 严重重复计算 | 只允许第 4 节公式；报表类型白名单 |
| `report_type` 注释与真实值不一致 | 错把报表类型当季度 | 保留上游原码；季度由 `end_date` 判定并校验 `end_type` |
| 把 `free_cashflow`/`fcff` 当 CFO-CapEx | 指标语义错位 | 三列分名、源值只做对照；已有 83,830 行反例基线 |
| 用投资现金流净额代替 CapEx | 混入处置、投资、并购现金流 | 仅用 `c_pay_acq_const_fiolta` |
| partial fields / `is_calc` 读穿覆盖 | 完整 canonical 行被 NULL 或异口径污染 | 必需字段并集、字段不全禁写、计算口径隔离 |
| current-snapshot 唯一键不保存修订 | 历史 as-of 不完整 | P0 fail closed；精确回测使用 P1 revision 表 |
| 新 mapping 上线后旧 watermark 跳过 | 历史列仍为空 | 本地 JSON 专项 manifest/cursor；不复用完成水位 |
| 约 3.2 GB 宽表做 ALTER/UPDATE | 锁、IO、redo/binlog、复制延迟 | instant DDL 探测、小批短事务、低峰、阈值自动暂停 |
| CapEx 原始空值/金融行业口径不适用 | 覆盖率低于股票数 | 不补 0、不猜代理；missing/drop 并分行业统计 |
| HK/US 中文科目映射不等价 | 跨市场误算 | P0 只启用 A 股；HK/US 后续单独制定 alias 与会计口径 |
| 日常 financial 作业仍 blocked | 历史有值但新披露不更新 | 上线条件包含 daily command 接线和 freshness 监控 |

最终建议：先用两列扩表 + 本地 JSON 提升解除结构化缺口，再实现按公告日可见的累计差分 TTM；不要为了复用现有 `fcff` 或 `free_cashflow` 而牺牲指标定义，也不要在 P0 混入跨市场和完整修订历史。
