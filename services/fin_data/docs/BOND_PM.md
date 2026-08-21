# 债券数据专题（BOND_PM）

> 更新：2026-08-21。覆盖债券看板的数据字典、采集链路、复合端点、口径与已知限制。
> 相关页面：dashboard「债券看板」。

## 1. 定位

债券模块是 dashboard 债券页的数据底座：把**问财额度受限**的中债即期 / DR007 / 政策利率
持久化到 fin-data MySQL，形成每日快照 + 曲线历史；复合端点读库优先（问财全空才回落库），前端不空白。
美债走 Tushare（无额度问题）：最新点现查，1 年 / 3 年前对比与利差历史优先读 `bond_curve_daily`。

**本批不包含**：沪深 300 PE、信用债 AA+（源已确认不可得）。

## 2. 数据字典（3 张表，2026-08-21）

### `bond_daily_snapshot` — 债券每日快照（每日一行，PK trade_date）

| 字段 | 类型 | 说明 |
|---|---|---|
| `trade_date` | DATE PK | 数据日期（优先中债 10Y date，其次 DR007 / 美债 date，全缺则当日） |
| `cn_1y` / `cn_2y` / `cn_5y` / `cn_10y` / `cn_30y` | DECIMAL(6,4) | 中债即期 % |
| `us_y2` / `us_y5` / `us_y10` / `us_y30` | DECIMAL(6,4) | 美债 % |
| `us_tips_10y` | DECIMAL(6,4) | 美 10Y TIPS % |
| `dr007` / `policy_rate` | DECIMAL(6,4) | DR007 / 7 天逆回购 % |
| `drift_bp` | DECIMAL(6,2) | DR007 − 政策利率（bp） |
| `shibor_on` / `shibor_3m` | DECIMAL(6,4) | Shibor ON / 3M % |
| `lpr_1y` / `lpr_5y` | DECIMAL(6,3) | LPR 1Y / 5Y % |
| `fut_t` / `fut_tf` / `fut_ts` | DECIMAL(10,3) | 国债期货主力收盘 |
| `dxy` | DECIMAL(8,3) | 美元指数 |
| `cn_us_spread` | DECIMAL(6,4) | 中美 10Y 利差（cn_10y − us_y10） |
| `collected_at` / `source` | DATETIME / VARCHAR(64) | 采集时间 / 数据源标识 |

- 来源：`crawl/crawl_bond_daily.py`（cron_tasks `bond_daily`，工作日 8:40，APScheduler 星期 0=周一）
- 写入：INSERT ... ON DUPLICATE KEY UPDATE（幂等；NULL 不覆盖已有值）
- 读取：`/api/v1/composite/bond-overview` 问财全空时读库最新行填 `cn_curve` / `funding`（note 标「库，trade_date」）；`funding.dr007_hist` 空时读本表最近 30 行 `dr007`
- 巡检：`crawl/crawl_bond_freshness.py`（`bond_freshness`，工作日 9:30）；快照或曲线 MAX(trade_date) 任一落后最近 3 个交易日钉钉告警（消息含两表日期）
- 晨报：`crawl/crawl_bond_daily_brief.py` 有当日行用库，无则 overview

### `bond_curve_daily` — 收益率曲线历史（每日一行，PK trade_date）

| 字段 | 类型 | 说明 |
|---|---|---|
| `trade_date` | DATE PK | 曲线日期 |
| `cn_1y` / `cn_2y` / `cn_5y` / `cn_10y` / `cn_30y` | DECIMAL(6,4) NULL | 中债即期 %（问财，仅每日积累） |
| `us_m1` / `us_m3` / `us_m6` / `us_y1` / `us_y2` / `us_y3` / `us_y5` / `us_y7` / `us_y10` / `us_y20` / `us_y30` | DECIMAL(6,4) NULL | 美债全期限 %（无 us_m2） |
| `us_tips_10y` | DECIMAL(6,4) NULL | 美 10Y TIPS % |
| `collected_at` / `source` | DATETIME / VARCHAR(64) | 采集时间 / 源 |

- 采集：`crawl_bond_daily` 与快照同一事务追加写（overview 已有字段）
- 回填：`scripts/backfill_bond_curve.py`
  - 美债：内部 HTTP `/api/v1/tushare/rate/us-tycr` 按 ≤400 天分段（2023-08-01 起）+ `us-trycr` y10；ON DUPLICATE KEY UPDATE **只更新美债列，不碰中债列**
  - 中债：从 `bond_daily_snapshot` 复制 `cn_*`（不假装问财历史回填）
- 读取：
  - `bond-curve` 中债：问财空 → `_curve_db_latest()`；1 年 / 3 年前对比问财不足 → 读库（库内 cn 行 < 250 则置空并 note）
  - `bond-curve` 美债：最新点现查 us-tycr；对比优先读库（库缺才一次大区间现查）
  - `bond-spreads`：中债利差 / 中美利差从本表现算（无衍生列）；库内中债 < 60 点回落问财；美债区间仍现查

### `bond_etf_daily` — 债券 ETF 日线（PK trade_date + symbol）

| 字段 | 类型 | 说明 |
|---|---|---|
| `trade_date` | DATE | 交易日 |
| `symbol` | VARCHAR(16) | TLT / IEF / SHY / HYG / LQD |
| `close` | DECIMAL(10,4) NULL | 收盘 |
| `change_pct` | DECIMAL(8,4) NULL | 涨跌幅 % |

- 采集：`crawl_bond_daily` 同一事务写 overview `etf[]`
- 回填：`/api/v1/web/history?symbol=X&days=365`（接口上限 365 交易日；730 会被 422）；单 symbol 失败跳过
- 本批读路径未改 ETF 现价（仍 web/quote）；表用于限频时后续降级

## 3. 采集链路

```
问财 / Tushare / web/quote
        │
        ▼
/api/v1/composite/bond-overview  ──工作日 8:40──► crawl_bond_daily.py ──► bond_daily_snapshot
        │                                                              ├──► bond_curve_daily
        │                                                              └──► bond_etf_daily
        └──问财全空──► 读库最新行 ──────────────────────────────────────────┘

backfill_bond_curve.py ── tushare us-tycr 3 年 ──► bond_curve_daily（美债）
                       ── snapshot cn_* 复制 ──► bond_curve_daily（中债，仅已有行）
                       ── web/history 365 日 ──► bond_etf_daily
```

- 采集窗口选工作日 8:40：问财额度约 0 点重置，晨间充足
- 问财当日额度用尽：overview 不伪造；库有则 note 标「库」；库空则 `_degraded` + 24h stale 文件回退
- 采集脚本也可 `--from-stale` 用 `data/bond_stale_cache.json` 验证字段映射
- 同一事务写入三表；ON DUPLICATE KEY UPDATE 只更新目标列（NULL 不覆盖）

## 4. 复合端点清单（/api/v1/composite/）

| 端点 | 数据 | 缓存/读库 |
|---|---|---|
| `bond-overview` | 中债曲线 / 美债 / Shibor / LPR / 期货 / ETF / 汇率 / 资金 | 成功 30min；问财空 → 读 `bond_daily_snapshot`；`dr007_hist` 空 → 快照最近 30 行；库也空才 stale |
| `bond-curve` | 中债 / 美债曲线 + 1 年 / 3 年前对比 | 成功 30min；中债问财空 → `bond_curve_daily`；美债现查，对比优先读库 |
| `bond-spreads` | 期限利差 + 中美 10Y | 成功 30min；读 `bond_curve_daily` 现算（≥60 点或 note）；美债 us-tycr 仍现查；读库失败回问财 |
| `bond-summary` | 数据形势总结（8 块规则解读：利率/曲线/资金/TIPS/期货） | 复用 bond-overview 缓存派生，不重复采集 |
| `bond-news-sentiment` | 债市快讯情绪 | 独立缓存 |

读库失败一律回原逻辑（问财 / stale），不破坏降级链。

## 5. 口径说明

- **中债即期**：问财指标名「国债收益率:N年」，单位 %
- **美债 / TIPS**：Tushare `us-tycr` / `us-trycr`，Treasury T+1
- **DR007**：银行间质押式回购 7 天；`drift_bp` = (DR007 − 7 天逆回购) × 100
- **trade_date**：优先中债 10Y 的 date，不是采集时钟
- **利差**：存储无衍生列，由 `bond-spreads` 从 `bond_curve_daily` 现算

## 6. 已知限制（2026-08-21）

| 项 | 现状 |
|---|---|
| 问财日额度 | 实测「今日次数已用完」后中债 / DR007 全空；依赖 8:40 采集窗口 + 读库 |
| 中债历史 | **只能每日积累**，不假装回填；1 年 / 3 年前中债对比需约 250/750 个交易日 |
| 沪深 300 PE | 源不可得，不在本批 |
| 信用债 AA+ | 源不可得，不在本批 |
| `cn_10y_hist` | 仍走问财；问财空时不伪造 |
| ETF 回填窗口 | `/web/history` days 上限 365（不是 730） |
| 周末新鲜度 | 工作日才采集；MAX(trade_date) 落后 3 个交易日才告警 |

## 7. 相关文档

- 表结构全量：`DATA_DICTIONARY.md`（§G bond_*）
- 方案与验收：`~/.agim-workspaces/agim/PROJECTS/bond-governance.md`
- 贵金属对照链路：`GOLD_PM.md`
