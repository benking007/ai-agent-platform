---
name: fin-data-paper-trade
description: 查询与驱动「策略模拟盘（paper-trade）」。支持总览、交易日历、策略跑批执行、到期平仓、持仓列表/详情、持仓刷新、历史 run 列表、成交流水。当前默认挂载策略 low-position-pick v3.2.1。适用于用户问「模拟盘现在怎么样」「策略今天跑过没」「持仓有哪些」「总收益率是多少」「让策略跑一下昨天」等。需本机 fin-data 服务已启动。API 根地址默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-paper-trade（策略模拟盘）

## 何时使用

当用户问题与"策略模拟交易 / 虚拟盘 / 策略业绩追踪"相关时，优先使用本技能：

- 问 **模拟盘总览 / 总资产 / 总收益率 / 胜率**
- 问 **当前持仓 / 已平仓持仓 / 某只持仓明细**
- 问 **策略最近跑了几次、结果如何**（runs 列表）
- 问 **成交流水 / 某股买卖记录**
- 运维侧：**触发一次策略执行**（`runs/execute`）、**到期自动平仓**（`runs/close-due`）、**刷新持仓最新价**（`positions/refresh`）
- 问 **某个月/某年交易日历**

当前默认绑定策略：**`low-position-pick` v3.2.1**（低位选股策略，从 fin-data 服务挂进此框架）。

典型问法：

- 「模拟盘收益率多少？」
- 「现在持仓有哪些？」
- 「让策略跑一下今天」
- 「哪些持仓到期该平仓？帮我平一下」
- 「把最近 10 次策略执行记录给我」
- 「所有成交流水，尤其是 002092 的」

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

### A. 总览与日历

#### 1）总览
- `GET /api/v1/paper-trade/overview`
- 返回字段：
  - `strategy_name`（如 `low-position-pick`）、`strategy_version`（如 `v3.2.1`）
  - `current_positions_count`、`closed_positions_count`
  - `total_win_rate`（总胜率）、`avg_return_rate`（平均收益率）
  - `latest_run_time`（最近一次跑批时间）
  - `virtual_principal`（虚拟本金）、`virtual_balance`（虚拟余额）、`market_value`（持仓市值）、`total_assets`（总资产）
  - `total_profit`（累计盈亏）、`total_profit_rate`（累计收益率）

#### 2）交易日历
- `GET /api/v1/paper-trade/calendar`
- 参数：
  - `market=ashare`（默认；A 股）
  - `year=2026` / `month=4`（可选，缩小范围）

---

### B. 策略跑批（Runs）

#### 1）跑批列表
- `GET /api/v1/paper-trade/runs?limit=50&offset=0`
- 返回 `{ "total", "count", "items":[ ... ] }`

#### 2）单次跑批详情
- `GET /api/v1/paper-trade/runs/{run_id}`

#### 3）**触发一次跑批**（写入操作）
- `POST /api/v1/paper-trade/runs/execute?trade_date=YYYY-MM-DD&dry_run=false`
- `trade_date` 必填；`dry_run=true` 时只模拟、不落库
- 常用于"让策略跑一下 {昨天/今天}"的用户请求

#### 4）**到期自动平仓**（写入操作）
- `POST /api/v1/paper-trade/runs/close-due?trade_date=YYYY-MM-DD`
- 按当天扫描所有应到期平仓的持仓并自动平仓，记录 closed_positions

---

### C. 持仓（Positions）

#### 1）持仓列表
- `GET /api/v1/paper-trade/positions`
- 参数：
  - `status=open|closed`（可选）
  - `pool_type`（可选）：按池子/信号类型过滤
  - `symbol=002092`（可选）：按标的过滤
  - `limit=100`（默认）/`offset=0`
  - `refresh=false`（默认）：设 true 时本次返回前触发一次最新价刷新

#### 2）持仓详情
- `GET /api/v1/paper-trade/positions/{position_id}`

#### 3）刷新持仓最新价（写入操作）
- `POST /api/v1/paper-trade/positions/refresh?write_snapshot=false`
- 拉取最新价并更新所有 `open` 持仓；`write_snapshot=true` 会额外落一份快照

---

### D. 成交流水（Trades）

- `GET /api/v1/paper-trade/trades`
- 参数：
  - `symbol=002092`（可选）
  - `side=buy|sell`（可选）
  - `limit=100` / `offset=0`

### E. 外部策略桥接（写入操作）

- `POST /api/v1/paper-trade/runs/import`：外部策略导入一次 run，返回 `run_id`
- `POST /api/v1/paper-trade/positions/import`：外部策略导入买入持仓
- `POST /api/v1/paper-trade/positions/{position_id}/close`：外部策略显式平仓

### F. RedK 短波监控

- `GET /api/v1/redk-short-wave/status`：聚合 RedK 状态、持仓、最近操作、定时任务状态
- `POST /api/v1/redk-short-wave/actions/dry-run-pick`：试跑选股
- `POST /api/v1/redk-short-wave/actions/real-pick`：触发真实选股任务
- `POST /api/v1/redk-short-wave/actions/force-close`：强制清仓
- `POST /api/v1/redk-short-wave/actions/pause` / `POST /api/v1/redk-short-wave/actions/resume`：暂停 / 恢复 RedK 定时任务

---

## 操作步骤（Agent 使用）

1. **查询类问题**（只读）：
   - 「模拟盘怎么样」→ `overview`
   - 「当前持仓」→ `positions?status=open&refresh=true`（想要最新价时再加 refresh）
   - 「持仓某股」→ `positions?symbol=xxx`
   - 「最近跑过几次」→ `runs?limit=10`
   - 「成交记录」→ `trades?symbol=xxx`
2. **执行类问题**（写入，⚠️ 需与用户确认交易日 / 是否 dry_run）：
   - 「让策略跑一下 YYYY-MM-DD」→ `runs/execute?trade_date=...`
   - 「今天该平仓的平一下」→ `runs/close-due?trade_date=...`
   - 「刷新一下持仓价」→ `positions/refresh`
3. **RedK 运维**：先查 `/api/v1/redk-short-wave/status`，写入类 actions 需管理密码且确认后执行。
4. **展示优先级**：优先展示 `symbol / status / pool_type / 开仓价 / 最新价 / 浮动盈亏 / 开仓日 / 到期日`。
5. **时间标注**：涉及金额/收益率时，必须标注 `latest_run_time` 或 `positions.updated_at`，避免使用过期数据。
6. **空数据处理**：当前（2026-04-21 探测）`overview` 返回 0 持仓、0 runs；这是**初始化后尚未跑批**的正常状态，不要误报故障。

---

## 与其他技能的协作

- **选股源头**：`low-position-pick` 策略自身的选股逻辑依赖 `fin-data-org-trade` / `fin-data-kline` / `fin-data-pool` 等底层能力。问"策略为什么选这只"时，可以查对应日期的这些底层池。
- **策略表现纵向对比**：`fin-data-strategies` 下其他策略（`org_consensus` / `popular_org` / `topic_leaders` / `emo_strength` / `flash_driven` / `industry_leader_consensus`）当前**尚未挂入** paper-trade 框架，仅在此技能范围追踪 `low-position-pick`。

---

## 背景：`low-position-pick` 策略

- 昨日（2026-04-20）日志记录该 API 曾故障待查；本次 fin-data 升级后以 `v3.2.1` 挂入 paper-trade 框架并能正常初始化，推测故障已随升级修复。
- 首次跑批可执行 `POST /api/v1/paper-trade/runs/execute?trade_date=2026-04-21&dry_run=true` 进行无副作用验证。

---

## 前置条件

- fin-data 服务运行中（`/health` 返回 `ok`）。
- A 股交易日历与实时报价通道可用（否则 `positions/refresh` 会拿不到最新价）。

---

**技能版本**: v1.0  
**创建日期**: 2026-04-21  
**当前策略**: low-position-pick v3.2.1（0 持仓 / 0 runs，待首次跑批）
