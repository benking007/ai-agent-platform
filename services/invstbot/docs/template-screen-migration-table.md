# 自动选股模板 ScreenSpec 迁移盘点

## v1.1 — 2026-09-09（C1/C2 与模板声明一致性修订）

### 口径与事实源

- 只读基线：`HEAD=27a65f7e2b9f453bcc4bbad71c99d73e36c9c459`（用户给定短 SHA `27a65f7` 与实测一致）。
- `task_template`：通过生产 MySQL 的 `START TRANSACTION READ ONLY` 读取 `key/task_type/prompt/card_config/var_defaults`，共 21 条；本表按 `docs/screen-routing-guide-dedup-design.md` v0.4 §4 取其中 15 条。范围外 6 条为 `fund_preview`、`est_alert`、`lockthrouth`、`market_state`、`Picks_and_shovels`、`three_good_student`。
- 15 条目标模板的 `task_type` 均等于 `key`。v1 的生产只读快照中只有 `breakout_20d.card_config` 已含 v1 ExecutionProfile，其余 14 条为 `{}`；这是迁移前数据事实，不代表 v1.1 overlay 的内建补缺声明。只有 `ma_flat_lie.var_defaults={"股票":"中际旭创"}`，其余 14 条为 `{}`。
- C1：`app/screen_spec.py` 的 `PREDICATE_FIELD_REGISTRY` 共 26 字段：`amplitude_5d`、`close`、`close_vs_ema`、`close_vs_high`、`close_vs_ma`、`consecutive_up_days`、`drawdown`、`free_cash_flow`、`is_multi_ma_bullish`、`ma5_vs_ma60`、`ma_slope`、`main_net_inflow`、`main_net_inflow_pct`、`netprofit_growth_yoy`、`pe_percentile`、`pe_ttm`、`price_change_pct`、`profit_growth_acceleration`、`realtime_price_change_pct`、`realtime_volume_ratio`、`revenue_growth_acceleration`、`revenue_growth_yoy`、`roe`、`rsi`、`turnover_rate`、`volume_ratio`。
- C2：`services/fin_data/services/screen_executor.py` 的镜像注册表同为 26 字段。`pe_percentile@3y/5y` 已实现，不再是静态 unsupported，但完整交易日窗口或有效 PE 覆盖不足时会 fail-closed；仍静态拒绝 `free_cash_flow`、`drawdown@3y/5y`、`netprofit_growth_yoy@ttm`、`revenue_growth_yoy@ttm`、`roe@ttm`。其余字段仍受数据覆盖、交易日和实时上游可用性约束。
- 盘点过程中出现了非本任务产生的并发未提交修改：`services/fin_data/services/screen_executor.py`、`services/fin_data/tests/test_screen_execute.py`、`services/invstbot/app/automation.py`、`services/invstbot/app/screen_spec.py`、`services/invstbot/app/templates.py`、`services/invstbot/tests/test_templates.py`。截至本版自检，这些差异涉及 3 个 screen-only 完整声明的透传/回填、C2 的 `as_of/resolved_as_of/data_as_of` 回执，以及本次同步依据的 4 个 C2 执行字段；本文只读引用，未修改实现。

判定口径：

- “谓词完整”表示 prompt 的全部筛选条件均可无损表达；“模板完整”还要求 kind、universe、分组/聚合与排序语义可落地。
- C1 的 `ScreenKind` 只接受 `screen_only/screen_then_analyze/screen_then_aggregate`；`market_aggregate/portfolio_diagnosis/single_asset_research` 不能作为 ScreenSpec.kind。
- C2 不持有 myfund 自选股，直接拒绝 `watchlist/selfstock/dynamic`，调用方须先解析成 `symbols/snapshot`；C2 也不做申万行业 group、市场 breadth 或组合权重聚合。
- JSON 中 P1/P2…用于逐谓词对照。`missing` 暂统一建议 `drop`；聚合类模板使用前必须另行评估缺失值对分母和板块计数的偏差。

### 15 模板迁移表

| 模板 key | task_type | kind（v0.4） | universe（mode + 依据） | conditions（JSON） | 可编译（C1） | 可执行（C2） | 缺口 / 阈值复核 | 备注 |
|---|---|---|---|---|---|---|---|---|
| `breakout_20d` | `breakout_20d` | `screen_only` | `{"mode":"screening","asset_type":"stock","filters":{"market":"A"}}`；prompt 为“全市场”，且该 universe 已真实验证 | `{"logic":"AND","predicates":[{"field_id":"close_vs_high","op":"gte","window":"20d","unit":"ratio","value":1.0,"missing":"drop"},{"field_id":"volume_ratio","op":"gt","window":"5d","unit":"ratio","value":1.5,"missing":"drop"},{"field_id":"amplitude_5d","op":"lte","window":"5d","unit":"percent","value":10,"missing":"drop"}]}` | P1/P2/P3 ✅；谓词及模板完整 | P1/P2/P3 ✅；**可直接执行** | 无阈值推断；采用已验证口径。prompt 的“用户自选池优先”未编码为双层优先级，但不改变已验证 screening universe | 按 `volume_ratio desc` 排序并输出“次日开盘关注”；生产快照中唯一已有 profile，overlay 则已登记 3 个完整声明 |
| `multi_ma_bullish` | `multi_ma_bullish` | `screen_only` | 默认 `screening`；v0.4 scope=universe，prompt 写“全市场（或自选池）” | `{"logic":"AND","predicates":[{"field_id":"is_multi_ma_bullish","op":"eq","window":"60d","unit":"boolean","value":true,"missing":"drop"},{"field_id":"ma_slope","op":"gt","window":"60d","unit":"percent","value":0,"missing":"drop"},{"field_id":"ma5_vs_ma60","op":"gt","window":"60d","unit":"percent","value":0,"missing":"drop"}]}` | P1/P2/P3 ✅；谓词及默认全市场模板完整 | P1/P2/P3 ✅；**完整声明已登记，待灰度** | 默认全市场无需额外能力；若选择自选池，myfund 仍须先解析并冻结为 `snapshot/symbols` | 按 `ma5_vs_ma60 asc` 排序；P1 覆盖 MA 多头排列与收盘站上 MA5，P2 单独保证 MA60 向上 |
| `growth_accelerator` | `growth_accelerator` | `screen_only` | `screening`；v0.4 scope=universe，prompt 未显式限定池 | `{"logic":"AND","predicates":[{"field_id":"profit_growth_acceleration","op":"gt","window":"latest_quarter","unit":"percentage_point","value":0,"missing":"drop"},{"field_id":"revenue_growth_acceleration","op":"gt","window":"latest_quarter","unit":"percentage_point","value":0,"missing":"drop"},{"field_id":"netprofit_growth_yoy","op":"gt","window":"latest_quarter","unit":"percent","value":15,"missing":"drop"}]}` | P1/P2/P3 ✅；谓词及模板完整 | P1/P2/P3 ✅；**完整声明已登记，待灰度** | 无字段缺口；阈值 0/0/15 均来自生产 prompt，净利绝对增速明确使用 `latest_quarter`，不使用 C2 明确拒绝的 `ttm` | 按 `profit_growth_acceleration desc` 排序，对应净利润增速提升幅度 |
| `hist_valuation_cheap` | `hist_valuation_cheap` | `screen_only` | `{"mode":"screening","asset_type":"stock","filters":{"market":"A"}}`；prompt 明确“全市场” | `{"logic":"AND","predicates":[{"field_id":"pe_ttm","op":"gt","window":"ttm","unit":"ratio","value":0,"missing":"drop"},{"field_id":"pe_percentile","op":"lt","window":"5y","unit":"percentile","value":0.2,"missing":"drop"}]}` | P1/P2 ✅；模板不完整 | P1/P2 在完整历史窗口下可执行；模板不完整 | 缺 `pb>0`、`pb_percentile@5y<0.2`、`listed_days>=3y`。生产 5 年 PE 历史尚不完整，P2 会按覆盖门 fail-closed；0.2 的 0~1 单位仍需人工确认 | legacy preset 0.3 与生产 prompt 的 20% 不一致；不得因 P2 已有实现就开放模板 |
| `cash_cow_real` | `cash_cow_real` | `screen_only` | 建议 `screening`；v0.4 scope=universe，prompt 未显式限定池 | `{"logic":"AND","predicates":[{"field_id":"free_cash_flow","op":"gt","window":"ttm","unit":"yuan","value":0,"missing":"drop"}]}` | P1 ✅，但仅为旧 preset 代理；模板不完整 | P1 ❌（C2 明确无 TTM 聚合）；模板不完整 | P1 不等价于 prompt 的“经营现金流/净利润连续 3 年均 >0.8”，**不建议直接回填**。缺 3 年现金流质量序列、3 年净利润均正且连续增长、最近季度经营现金流同比 >0 | 需要财务多期、完整年度与报告期点时一致性；不能用单期 `fcff>0` 冒充 |
| `ma_quarter_break` | `ma_quarter_break` | `screen_then_analyze` | 建议 `screening`；“扫描”且 v0.4 scope=topk | `{"logic":"AND","predicates":[{"field_id":"close_vs_ma","op":"crosses_above","window":"250d","unit":"ratio","value":1.0,"missing":"drop"},{"field_id":"volume_ratio","op":"gt","window":"10d","unit":"ratio","value":1.3,"missing":"drop"}]}` | P1/P2 ✅；模板不完整 | P1/P2 ✅；模板不完整 | 缺 `ma_slope@250d>0`。阈值来自 prompt；当前 legacy preset 错用 `60d`，迁移时必须改为 `250d` | prompt 含“可试仓”，分析阶段必须保留 advice safety；P1 已表达今日上穿/昨日未站上 |
| `weekly_turn_corner` | `weekly_turn_corner` | `screen_then_analyze` | 建议 `screening`；“扫描周线”且 v0.4 scope=topk | `{"logic":"AND","predicates":[{"field_id":"close_vs_ma","op":"gt","window":"120d","unit":"ratio","value":1.0,"missing":"drop"}]}` | P1 ✅，但仅为日线代理；模板不完整 | P1 ✅，但仅为日线代理；模板不完整 | **需人工复核**：`120d` 只是注册表内最接近 20 周的窗口，不等价于周线 MA20；缺周线 `MACD(DIFF crosses DEA)`、严格周线 MA20、近 5 周振幅 <20%。现有 legacy `price_change_pct@5d>0` 更不等价 | 建议先扩充 weekly timeframe，不要按当前代理上线；prompt 含买入/止损建议，需 advice safety |
| `ten_day_slash` | `ten_day_slash` | `screen_then_analyze` | `{"mode":"dynamic","asset_type":"stock","ref":"watchlist"}`；prompt 明确“我的自选股” | `{"logic":"AND","predicates":[{"field_id":"price_change_pct","op":"lt","window":"10d","unit":"percent","value":-15,"missing":"drop"},{"field_id":"rsi","op":"lt","window":"14d","unit":"score","value":30,"missing":"drop"}]}` | P1/P2 ✅；谓词完整 | P1/P2 ✅；但 direct C2 ❌（`dynamic` 未解析） | myfund 必须先冻结自选池为 `snapshot/symbols`；阈值均来自 prompt | 解析 snapshot 后，谓词层可直接执行；prompt 含止盈/快进快出建议，需 advice safety |
| `big_money_flow` | `big_money_flow` | `screen_then_analyze`（subject=`sector`） | `{"mode":"screening","asset_type":"stock","filters":{"market":"A"}}`；先全市场筛股，再按申万一级行业 group | `{"logic":"AND","predicates":[{"field_id":"price_change_pct","op":"gt","window":"1d","unit":"percent","value":3,"missing":"drop"}]}` | P1 ✅；模板不完整 | P1 ✅；模板不完整 | 缺 `amount_ratio@5d>2`、`amount@1d>5亿元`；`volume_ratio` 不是成交额倍数，不可替代。还缺申万一级点时映射、行业计数/TOP3、代表股成交额增幅。`main_net_inflow` 是分析证据，不应擅自变成筛选阈值 | C2 已读取 kline `amount`，但未注册/实现为谓词；sector group 是阶段一输出形态缺口 |
| `sudden_heavy_volume` | `sudden_heavy_volume` | `screen_then_analyze`（subject=`sector`） | `{"mode":"screening","asset_type":"stock","filters":{"market":"A"}}`；全市场筛股后按板块 group | `{"logic":"AND","predicates":[{"field_id":"volume_ratio","op":"gt","window":"10d","unit":"ratio","value":2.5,"missing":"drop"},{"field_id":"price_change_pct","op":"between","window":"1d","unit":"percent","value":[-2,2],"missing":"drop"},{"field_id":"turnover_rate","op":"gt","window":"1d","unit":"percent","value":5,"missing":"drop"}]}` | P1/P2/P3 ✅；谓词完整 | P1/P2/P3 ✅；但完整模板 direct ❌（无 group） | 阈值均来自 prompt；缺申万行业点时映射、板块集中度/排序及组级快照。`main_net_inflow` 仅用于后续吸筹/对倒分析 | 资产筛选可直接执行，是补齐 group 后最接近上线的 sector 模板 |
| `continuous_climbing` | `continuous_climbing` | `screen_then_aggregate`（subject=`sector`） | `{"mode":"screening","asset_type":"stock","filters":{"market":"A"}}`；全市场扫描后按板块聚合 | `{"logic":"AND","predicates":[{"field_id":"consecutive_up_days","op":"gte","window":"10d","unit":"count","value":4,"missing":"drop"},{"field_id":"price_change_pct","op":"gt","window":"10d","unit":"percent","value":8,"missing":"drop"}]}` | P1/P2 ✅，仅覆盖连涨分支；模板不完整 | P1/P2 ✅，仅覆盖连涨分支；模板不完整 | **需人工复核**：prompt 未给累计涨跌幅窗口，暂取 10d。缺 `consecutive_down_days>=4`；现有 flat AND/OR 不能表达 `(连涨天数 AND 涨幅) OR (连跌天数 AND 跌幅)`；还缺板块聚合与共性/个股行为判定 | 建议拆成两个 ScreenSpec 再聚合，或扩展嵌套 AST；不得把四条件平铺为 OR |
| `market_breadth` | `market_breadth` | `market_aggregate` | `{"mode":"screening","asset_type":"stock","filters":{"market":"A","exclude_st":true,"min_listed_days":60}}`；prompt 明确全市场并剔除 ST/上市不足 60 日 | `{"logic":"AND","predicates":[]}`（非有效 ScreenSpec，仅表示无可映射个股筛选谓词） | ❌：kind 非 ScreenKind，且无 breadth 聚合字段 | ❌：screen executor 无 market aggregate；`exclude_st/min_listed_days` 也未执行 | 缺涨跌家数/比例、中位数、>3% 家数、非 ST 涨跌停数、指数对照及条件结论引擎；阈值 70%/30%/40%-60%/1%/0.5% 均来自 prompt | 应走专用 market aggregate 契约/执行器，不应硬塞 ScreenSpec |
| `high_low_alert` | `high_low_alert` | `portfolio_diagnosis` | `{"mode":"dynamic","asset_type":"stock","ref":"watchlist"}`；prompt 明确用户自选股 | `{"logic":"AND","predicates":[]}`（无 60 日新高/新低等价字段） | ❌：kind 非 ScreenKind；`close_vs_high` 只有 20d，且无 `close_vs_low` | ❌：无自选直读、60d high/low 与组合计数/比较 | 缺 `close_vs_high@60d`、`close_vs_low@60d`、新高/新低计数比较；仓位 70%/50% 建议触发 advice safety | 先将 watchlist 冻结为 snapshot 仍不足以完成聚合 |
| `sector_traffic_light` | `sector_traffic_light` | `portfolio_diagnosis` | `{"mode":"dynamic","asset_type":"stock","ref":"watchlist"}`；prompt 明确“我的自选股”，随后按申万一级行业分组 | `{"logic":"AND","predicates":[]}`（无组合行业占比谓词） | ❌：kind 非 ScreenKind；无组合权重/行业暴露字段 | ❌：无自选直读、申万 group 与组合占比 | 缺持仓权重事实源、申万一级点时映射、行业占比与红黄绿分类。**需人工复核**“占比”按持仓市值、成本还是股票只数；30%/15% 来自 prompt | prompt 含减磅/关注龙头建议，但 v0.4 标为无需 advice safety，发布前应再做政策复核 |
| `ma_flat_lie` | `ma_flat_lie` | `single_asset_research` | `{"mode":"snapshot","asset_type":"stock","symbols":["<股票运行时解析代码>"]}`；prompt 是单股 `<股票>` | `{"logic":"AND","predicates":[{"field_id":"close_vs_ma","op":"gt","window":"250d","unit":"ratio","value":1.0,"missing":"drop"}]}` | P1 ✅；但 kind 禁入 ScreenSpec，模板不完整 | P1 ✅（若单独调用）；模板不可按 C2 screen 路由 | 缺 `ma_slope@250d>=0`；placeholder 必须先解析成真实 A 股代码。阈值 1.0 来自“站上年线” | v0.4 明确保留 `single_asset_research`，不纳入批量筛选回填 |

### screen_only 声明登记备注（v1.1，2026-09-09）

- `multi_ma_bullish`：已登记完整语义：`is_multi_ma_bullish@60d eq true`、`ma_slope@60d gt 0 percent`、`ma5_vs_ma60@60d gt 0 percent`，并按 `ma5_vs_ma60 asc` 排序。默认 universe 为全市场 `screening`；选择自选池时，myfund 仍需先解析并冻结为 `snapshot/symbols`。状态为“完整声明已登记，待灰度”。
- `growth_accelerator`：已登记完整语义：`profit_growth_acceleration@latest_quarter gt 0 percentage_point`、`revenue_growth_acceleration@latest_quarter gt 0 percentage_point`、`netprofit_growth_yoy@latest_quarter gt 15 percent`，并按 `profit_growth_acceleration desc` 排序。状态为“完整声明已登记，待灰度”。
- 上述“完整声明已登记”只表示当前 overlay 的 C1 声明与 C2 执行能力齐备，不等于已部署、已迁移生产或已开放执行；生产 allowlist 仍只允许 `breakout_20d`。实际开放须逐模板走 fixture、最终测试和灰度，并核验每个必需谓词 `executed=true`。

### 可执行率摘要

- 严格模板口径（完整复现 prompt + 合法 kind/universe + C2 无外部补丁即可完成阶段一输出）：**3/15 = 20%（2 成）**，为 `breakout_20d`、`multi_ma_bullish`、`growth_accelerator`；在 5 个 `screen_only` 模板中为 **3/5 = 60%**。
- 仅看筛选谓词层：**5/15 = 33.3%（约 3.3 成）** 的全部 prompt 筛选谓词已在 C1/C2 覆盖：`breakout_20d`、`multi_ma_bullish`、`growth_accelerator`、`ten_day_slash`、`sudden_heavy_volume`。后两者仍分别依赖 watchlist→snapshot 和 sector group，不能计入“直接执行”。
- C2 会跳过 unsupported 谓词并继续用剩余谓词筛选；因此“部分可执行”不能当成模板可执行，否则 AND 条件会被放宽并产生假阳性。

### 建议批量回填顺序（按 C2 支持度）

1. **保持并逐只灰度完整模板**：先只开放 `breakout_20d`；`multi_ma_bullish`、`growth_accelerator` 各自补 fixture 并通过后，再用已落地的 task/kind allowlist 逐只加入，核对完整谓词回执、排序与空结果语义后再扩大。
2. **谓词已全通，只补边界能力**：`ten_day_slash`（先做 watchlist→snapshot + advice safety），再 `sudden_heavy_volume`（补申万 sector group/组级快照）。
3. **只缺一个核心谓词**：`ma_quarter_break`（`ma_slope@250d`；当前新字段仅注册 `60d`）。
4. **有可复用部分、需扩注册表/布尔结构**：`big_money_flow`（成交额与成交额倍数 + group）→ `continuous_climbing`（连跌天数 + 嵌套逻辑 + group）。
5. **需要新时序/财务能力**：`hist_valuation_cheap`（点时一致的 PE/PB 历史分位 + 上市年龄）→ `cash_cow_real`（完整年度多期现金流质量）→ `weekly_turn_corner`（周线 timeframe、MACD 与 5 周振幅）。
6. **走专用非 ScreenSpec 执行器**：`market_breadth` → `high_low_alert` → `sector_traffic_light`；`ma_flat_lie` 保持 `single_asset_research`，不批量回填到 ScreenSpec。

### 主要风险清单

1. **部分执行放宽条件**：C2 对单个 unsupported 谓词不会 fail-closed，而会继续组合已执行谓词；回填发布门槛必须要求每个必需谓词 `executed=true`。
2. **sector group 依赖**：`big_money_flow/sudden_heavy_volume/continuous_climbing` 需要点时一致的申万一级映射、组键稳定性、组内缺失处理、计数/集中度、TOP3 和代表股选择；当前 C2 只返回资产候选。
3. **universe 语义漂移**：C2 拒绝 `dynamic/watchlist/selfstock`；`filters` 除 `market` 外当前不执行。`exclude_st/min_listed_days/group_by` 写进 JSON 并不代表已生效。
4. **日线/周线和盘中口径**：周线条件不能用日线近似直接上线；“今日收盘/成交量”在盘中未收盘时会形成时点偏差。
5. **财务与估值点时一致性**：报告期、公告日、TTM、完整年度和历史分位必须防未来函数；`fcff` 报告期值不能冒充 TTM，自由现金流也不能冒充经营现金流质量。
6. **布尔表达能力**：flat `logic=AND/OR` 不能表达 `continuous_climbing` 的两组 AND 再 OR，建议拆分双 ScreenSpec 或引入嵌套 AST。
7. **排序字段约束**：C2 只允许按已执行谓词字段排序；`multi_ma_bullish` 已将 `ma5_vs_ma60` 同时登记为必需谓词与排序字段，其他模板仍不得按 unsupported 字段或未执行的 sector 组计数排序。
8. **缺失值偏差**：统一 `missing=drop` 对单股筛选较安全，但会系统性压低板块计数和市场 breadth；聚合任务需要明确分母、覆盖率阈值和不完整数据的拒绝策略。
9. **建议安全边界**：`ma_quarter_break/weekly_turn_corner/ten_day_slash/high_low_alert` 含试仓、买入、止损、止盈或仓位建议，必须保留 v0.4 的 advice safety；`sector_traffic_light` 的 v0.4 标记与 prompt 文案存在冲突，需发布前复核。
