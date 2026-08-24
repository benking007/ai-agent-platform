# 债券数据专题（BOND_PM）

> 更新：2026-08-22。覆盖债券看板的数据字典、采集链路、复合端点、口径与已知限制。
> 相关页面：dashboard「债券看板」。

## 1. 定位

债券模块是 dashboard 债券页的数据底座：中债主源为**官网到期收益率**；问财即期仅作官网失败备用。
**查询策略（2026-08-22 起）：日频数据库优先**——`bond_curve_daily` / `bond_curve_credit` / `bond_macro_daily` 库新鲜（<3 自然日）直接读库，实时源（官网/tushare/问财）仅补缺并幂等落库；盘中数据（期货/Shibor/美债现价）保持实时。
**yfinance 依赖项三级降级（2026-08-22 起）**：ETF 5 只实时价 / USDCNY / DXY —— Yahoo → 腾讯（USDCNY 走 whUSDCNY；DXY 无腾讯源走 gold-extra）→ DB 缓存（`realtime_quote_cache`，见数据字典 §H），全源失败才 available=false。
宏观问财额度受限时读 `bond_macro_daily`（note 标「库，date」），库也空才 null。

**读取端 cn 一律走 `bond_curve_daily`（到期口径）**，不再读 `bond_daily_snapshot.cn_*`（快照 cn 列仅历史兼容）。
快照表仍承担 DR007 / 政策利率 / 资金面序列。

## 2. 数据字典（5 张表，2026-08-22）

### `bond_daily_snapshot` — 债券每日快照（每日一行，PK trade_date）

| 字段 | 类型 | 说明 |
|---|---|---|
| `trade_date` | DATE PK | 数据日期（优先中债官网 asof） |
| `cn_1y` / `cn_2y` / `cn_5y` / `cn_10y` / `cn_30y` | DECIMAL(6,4) | **中债到期 %**（采集统一官网到期；读路径不使用） |
| `us_y2` / `us_y5` / `us_y10` / `us_y30` | DECIMAL(6,4) | 美债 % |
| `us_tips_10y` | DECIMAL(6,4) | 美 10Y TIPS % |
| `dr007` / `policy_rate` | DECIMAL(6,4) | DR007 / 7 天逆回购 % |
| `drift_bp` | DECIMAL(6,2) | DR007 − 政策利率（bp） |
| `shibor_on` / `shibor_3m` | DECIMAL(6,4) | Shibor ON / 3M % |
| `lpr_1y` / `lpr_5y` | DECIMAL(6,3) | LPR 1Y / 5Y % |
| `fut_t` / `fut_tf` / `fut_ts` | DECIMAL(10,3) | 国债期货主力收盘 |
| `dxy` | DECIMAL(8,3) | 美元指数 |
| `cn_us_spread` | DECIMAL(6,4) | 中美 10Y 利差（cn_10y − us_y10） |
| `collected_at` / `source` | DATETIME / VARCHAR(64) | 采集时间 / 官网成功标「中债官网-到期」 |

- 来源：`crawl/crawl_bond_daily.py`（cron_tasks `bond_daily`，工作日 8:40）
- 写入：INSERT ... ON DUPLICATE KEY UPDATE（幂等；NULL 不覆盖已有值）
- 读取：`funding` 空时读本表最新行的 dr007/政策；`dr007_hist` 空时读最近 30 行 `dr007`
- **不读** 本表 `cn_*`（overview/curve/spreads 的 cn 走曲线表）

### `bond_curve_daily` — 收益率曲线历史（每日一行，PK trade_date）

| 字段 | 类型 | 说明 |
|---|---|---|
| `trade_date` | DATE PK | 曲线日期 |
| `cn_1y` / `cn_2y` / `cn_5y` / `cn_10y` / `cn_30y` | DECIMAL(6,4) NULL | **中债到期 %**（官网；已回填历史） |
| `cn_cdb_10y` / `cn_mtn_aaa_10y` / `cn_mtn_aaplus_5y` / `cn_mtn_aa_5y` | DECIMAL(6,4) NULL | 宽表单期限信用列（官网有值才写） |
| `us_*` 11 期限 + `us_tips_10y` | DECIMAL(6,4) NULL | 美债全期限 / TIPS |
| `collected_at` / `source` | DATETIME / VARCHAR(64) | 采集时间 / 源 |

- 采集：`crawl_bond_daily` 与快照同事务写 cn（官网到期覆盖）
- 回填：`scripts/backfill_cn_curve.py`（国债到期 3 年）；美债 `backfill_bond_curve.py`
- 读取：overview / curve / spreads 的 **cn 一律本表**

### `bond_curve_credit` — 信用债全期限长表（PK trade_date + curve_type + term）

| 字段 | 类型 | 说明 |
|---|---|---|
| `trade_date` | DATE | 曲线日期 |
| `curve_type` | VARCHAR(16) | `cdb` / `mtn_aaa` / `mtn_aaplus` / `mtn_aa` / `chengtou_aaa` |
| `term` | DECIMAL(4,2) | 期限（年） |
| `yield_val` | DECIMAL(6,4) | 到期收益率 % |
| `source` / `collected_at` | VARCHAR(32) / DATETIME | 默认「中债官网-到期」 |

- 采集：`crawl_bond_daily` 调 `_chinabond_yc` 拉 5 条曲线全期限；官网失败跳过不阻塞
- 回填：`scripts/backfill_bond_credit.py` 近 30 个交易日 downBzqxDetail xlsx；节假日/空表跳过

### `bond_macro_daily` — 宏观日表（PK trade_date + indicator）

| 字段 | 类型 | 说明 |
|---|---|---|
| `trade_date` | DATE | 指标日期 |
| `indicator` | VARCHAR(32) | `cpi` / `ppi` / `iavg` / `retail` / `fai` / `m1` / `loan` |
| `value` / `unit` | DECIMAL(12,4) / VARCHAR(8) | 问财成功值；单位 % 或 亿 |
| `source` / `collected_at` | VARCHAR(32) / DATETIME | 默认「问财」 |

- 采集：`crawl_bond_daily` 调 `/composite/bond-macro-ext`，**只写问财成功值**（note 含「库」的不回写）
- **不假装回填**：问财历史不可得，只从当日采集起积累
- 读取：`bond-macro-ext` 问财失败 → 各 indicator 最新行，note「库，date」；库也空才 null

### `bond_etf_daily` — 债券 ETF 日线（PK trade_date + symbol）

未改：TLT / IEF / SHY / HYG / LQD。

## 3. 采集链路

```
中债官网到期 / 问财 / Tushare / web/quote
        │
        ▼
/api/v1/composite/bond-overview  ──工作日 8:40──► crawl_bond_daily.py
        │                                          ├──► bond_daily_snapshot（cn=官网到期）
        │                                          ├──► bond_curve_daily（cn=官网到期）
        │                                          ├──► bond_etf_daily
        │                                          ├──► bond_curve_credit（5 曲线全期限）
        │                                          └──► bond_macro_daily（问财成功值）
        └──官网/问财空──► 读 bond_curve_daily（cn）+ 快照 funding

bond-macro-ext 问财失败 ──► bond_macro_daily 最新行

backfill_bond_credit.py ── 近 30 交易日 xlsx ──► bond_curve_credit
```

- 快照 `cn_*` 采集统一官网到期；官网失败保留 overview/问财原链
- 信用长表 / 宏观写入失败不阻塞快照
- 宏观不从历史问财回填

## 4. 复合端点清单（/api/v1/composite/）

| 端点 | 数据 | 缓存/读库 |
|---|---|---|
| `bond-overview` | 中债曲线 / 美债 / Shibor / LPR / 期货 / ETF / 汇率 / 资金 | 成功 30min；cn 官网→问财→**曲线表**；funding 空→快照；`dr007_hist`→快照 30 行；**ETF/USDCNY/DXY 三级降级（Yahoo→腾讯/gold-extra→realtime_quote_cache）** |
| `bond-curve` | 中债 / 美债曲线 + 1 年 / 3 年前对比 | 成功 30min；**库优先**（`bond_curve_daily` <3 日）；库陈旧 → 官网/tushare 现查并落库 |
| `bond-spreads` | 期限利差 + 中美 10Y | 成功 30min；读 `bond_curve_daily` 现算（约 131 点） |
| `bond-macro-ext` | CPI/PPI/工业增加值/社零/固投/M1/新增贷款 | **库优先**（`bond_macro_daily`）；缺项才问财并落库 |
| `bond-credit-curve` | 信用债到期 + 国债并排 | **库优先**（`bond_curve_credit` + 曲线表同日 cn）；库陈旧 → 官网现查 |
| `bond-credit-spread-history` | 信用利差历史序列（curve+term） | 纯库查询：长表 JOIN 曲线表现算 `spread_bp`；成功 30min |
| `bond-macro-history` | 宏观历史（indicator） | 纯库查询 `bond_macro_daily`；成功 30min |
| `bond-etf-history` | ETF 日线历史（symbol） | 纯库查询 `bond_etf_daily`；成功 30min |
| `bond-summary` | 形势解读 | 复用 overview 缓存 |

## 5. 口径说明

- **中债到期（主源）**：中债官网 ycDetail / downBzqxDetail，单位 %；读取端 cn 只认此口径（曲线表）。周末/HTML 空则回退最近交易日 xlsx
- **中债即期（备用）**：问财「国债收益率:N年」；仅官网失败时现查，**不再作为读库口径**
- **口径治理（2026-08-22）**：快照 `cn_*` 采集覆盖为官网到期，source 标「中债官网-到期」；DDL COMMENT 改为「中债到期 %」。8/21 前快照行可能仍是问财即期，属历史兼容，读取端已不走快照 cn
- **美债 / TIPS**：Tushare `us-tycr` / `us-trycr`
- **DR007**：银行间质押式回购 7 天；`drift_bp` = (DR007 − 7 天逆回购) × 100
- **利差**：无衍生列，由 `bond-spreads` 从 `bond_curve_daily` 现算

## 6. 已知限制（2026-08-22）

| 项 | 现状 |
|---|---|
| 问财日额度 | 中债 / DR007 / 宏观扩展依赖 8:40 窗口 + 读库；中债主源已切官网（无额度问题） |
| 宏观历史 | **只从当日采集积累**（2026-08-21 起），不假装问财回填 |
| 信用长表历史 | 2026-07-13 起（30 交易日回填 + 每日采集）；信用利差历史随积累变厚 |
| 中债 1 年 / 3 年前对比 | ✅ 已可用（官网 3 年回填，曲线表 cn ~800 行） |
| 信用债品种 | 仅 5 品种（国开/中票 AAA/AA+/AA/城投 AAA）；AA+/AA/城投仅短端（官网发布范围） |
| ETF 回填窗口 | `/web/history` days 上限 365（1 年） |
| 周末新鲜度 | 工作日才采集；MAX(trade_date) 落后 3 个交易日告警；周末官网 HTML 空回退最近交易日 xlsx |
| loan 指标 | 问财与库均空（前端"—"），待问财额度恢复后采集积累 |
| ETF 实时价 / USDCNY / DXY | yfinance 限频已三级降级（腾讯/gold-extra/DB 缓存）；DXY 无腾讯源，二级走 gold-extra |

## 7. 前端刷新（2026-08-24）

- 页面：`apps/dashboard/static/findata/page_bond.js`，hash `#bond`
- 徽标：`#bond-refresh-badge`，文案「数据时间 {as_of|fetched_at|date_label} · 每 5 分钟自动刷新」（无时间字段则只显示刷新说明）
- 低频：工作日 09:00–17:30 每 5 分钟 `loadAll(false)`；`document.hidden` / 切走本页 / hash 非 `#bond` 时跳过
- 盘中：总览已含 DR007 / Shibor / 期货 / ETF 现价，保留既有 60 秒 `_overviewTimer`（同样受 hidden / 时段 / hash 约束）
- 资讯：既有 60 秒新闻轮询不变；手动「刷新」仍走 `loadAll(true)`
- 调试：`window.__fdBondRefresh`；hash `?refresh_ms=20000` 可临时缩短低频间隔（10s–600s）

## 8. 相关文档

- 表结构全量：`DATA_DICTIONARY.md`（§G bond_*）
- 方案与验收：`~/.agim-workspaces/agim/PROJECTS/bond-governance.md`
- 贵金属对照链路：`GOLD_PM.md`
