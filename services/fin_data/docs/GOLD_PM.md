# 贵金属数据专题（GOLD_PM）

> 更新：2026-08-24。覆盖贵金属看板的数据字典、采集链路、复合端点、口径与已知限制。
> 相关页面：dashboard「贵金属行情」（apps/dashboard/static/findata/page_precious.js）。

## 1. 定位

贵金属模块是 dashboard「贵金属行情」页的数据底座：把**外部抓取、无稳定历史源**的数据
（GLD/SLV ETF 持仓、DXY、上期所仓单、CFTC COT）持久化到 fin-data MySQL，形成每日快照
与逐日历史；复合端点读库优先、抓取兜底，前端展示 10 个区块。
**实时报价三级降级（2026-08-22 起）**：Yahoo → 腾讯 → DB 缓存（`realtime_quote_cache`，
见数据字典 §H），确保矿股 ETF / 伦敦金等页面数据不空。

## 2. 数据字典（gold_* 3 张新表 + 共享缓存表，2026-08-21~22）

> `realtime_quote_cache`（GDX/GDXJ/SIL/SILJ 等实时报价 DB 缓存）字段见 [`DATA_DICTIONARY.md`](./DATA_DICTIONARY.md) §H。

### `gold_pm_daily_snapshot` — 贵金属每日快照（每日一行，PK trade_date）

| 字段 | 类型 | 说明 |
|---|---|---|
| `trade_date` | DATE PK | 数据日期（取 GLD 数据日，YYYY-MM-DD） |
| `gld_tons` / `gld_tons_chg` | DECIMAL(12,2)/(10,2) | GLD 持仓吨数 / 较上日变化 |
| `slv_tons` / `slv_tons_chg` | DECIMAL(12,2)/(10,2) | SLV 持仓吨数 / 较上日变化 |
| `dxy` / `dxy_pct_chg` | DECIMAL(8,3)/(8,3) | 美元指数（FXCM 六币种官方权重）/ 日涨跌% |
| `au_wh_kg` / `au_wh_chg_kg` | DECIMAL(14,2)/(12,2) | 沪金仓单（千克）/ 日变化 |
| `ag_wh_kg` / `ag_wh_chg_kg` | DECIMAL(14,2)/(12,2) | 沪银仓单（千克，多仓库合计）/ 日变化 |
| `cftc_gold_net` / `cftc_as_of` | DECIMAL(14,2)/DATE | CFTC COMEX 金非商业净多 / 报告日 |
| `gsr` / `xau_usd` / `xag_usd` | DECIMAL(8,2)/(10,2)/(8,3) | 金银比 / 伦敦金 USD/oz / 伦敦银 USD/oz（2026-08-21 新增，回填 933 行） |
| `tips_10y` | DECIMAL(6,3) | 美 10Y TIPS 实际利率 %（2026-08-21 新增） |
| `collected_at` / `source` | DATETIME / VARCHAR(64) | 采集时间 / 数据源标识 |

- 来源：`crawl/crawl_gold_pm.py`（cron_tasks id=33，工作日 8:40，APScheduler 星期 0=周一）
- 写入：INSERT ... ON DUPLICATE KEY UPDATE（幂等）
- 读取：`/api/v1/composite/gold-market-extra` 读库优先（db_hit=true），未命中才抓取并回写

### `gold_etf_holdings_history` — ETF 持仓逐日历史（PK trade_date+product）

| 字段 | 类型 | 说明 |
|---|---|---|
| `trade_date` | DATE PK | 数据日期 |
| `product` | VARCHAR(8) PK | GLD / SLV |
| `tons` / `change_tons` | DECIMAL(12,2)/(10,2) | 持仓吨数 / 较上日变化 |
| `ounces` | DECIMAL(20,2) | 总盎司（GLD 有，SLV 无） |
| `nav_usd` | DECIMAL(20,2) | 总净值美元（GLD 有，SLV 无） |
| `source` | VARCHAR(64) | SPDR historical-archive / iShares SSR |

- GLD 全量回填 5471 行（2026-08-21）；SLV 自 2026-08-21 起每日追加（迁移自 data/etf_slv_history.json，json 已删除）
- 读取：`/api/v1/composite/gold-etf-history?product=GLD&days=90`

### `gold_cot_weekly` — CFTC COT 周持仓历史（PK report_date）

| 字段 | 类型 | 说明 |
|---|---|---|
| `report_date` | DATE PK | CFTC 报告日（周二发布、周五数据） |
| `noncomm_long` / `noncomm_short` / `noncomm_net` | DECIMAL(14,2) | 非商业多/空/净持仓 |
| `open_interest` | DECIMAL(14,2) | 总持仓 |
| `net_pct_in_window` | DECIMAL(6,2) | 净多在窗口内百分位（≥30 条样本才计算） |
| `weekly_net_change` | DECIMAL(14,2) | 较上周净多变化 |
| `window_samples` / `source` | INT / VARCHAR(64) | 分位样本数 / socrata |
| `updated_at` | DATETIME | 更新时间 |

- 回填 155 行（2023-08 起，Socrata 公开 API 免 key）；crawl_gold_pm.py 每日增量同步
- `gold-context` 的 CFTC 论据：读库计算分位/周变（≥30 条）→ 库不足才回退 Socrata 并回写

## 3. 采集链路

```
外部源                                            采集任务                        MySQL               复合端点                    前端
SPDR api.spdrgoldshares.com xlsx ─┐                                             ┌→ gold_pm_daily_snapshot ──┐
iShares 产品页 SSR（cookie+ajax） ─┼→ crawl/crawl_gold_pm.py（工作日 8:40）→ 落库 ─┼→ gold_etf_holdings_history ─┼→ /api/v1/composite/* ─→ dashboard 贵金属页
Socrata CFTC（每周增量）          ─┤                                             └→ gold_cot_weekly ─────────┘
FXCM 六币种（DXY 计算）           ─┤
tushare fut/wsr（仓单区间）       ─┘
```

- 采集幂等（INSERT IGNORE / ON DUPLICATE KEY UPDATE），可重复执行
- 晨报：`crawl/crawl_gold_daily_brief.py`（cron_tasks id=34，工作日 8:50）→ reports/gold_daily_brief_YYYYMMDD.md + 钉钉推送（redk dispatch 机制，事件 key 幂等）

## 4. 复合端点清单（/api/v1/composite/）

| 端点 | 数据 | 缓存/读库 |
|---|---|---|
| `gold-market-extra` | GLD/SLV 持仓 + DXY + 金银仓单 + 解读 | 读库优先（当日快照），未命中抓取并回写；ETF/仓单 6h、DXY 30min |
| `gold-etf-history` | ETF 持仓逐日序列（GLD/SLV，days≤500） | 库 |
| `gold-extra-history` | 走势序列 gld/slv/dxy/au_wh/ag_wh（days≤365） | GLD/SLV 库；DXY FXCM 重算；仓单 fut/wsr 区间；30min |
| `gold-cross-ratios` | 金铂/金铜/金油比 + 矿业指数 GDX/GDXJ/SIL/SILJ + 解读（金铜/金油 90 日分位） | 矿业 ETF 三级降级（Yahoo→腾讯→DB）；金铜/金油国内口径回退 SHFE/INE；成功缓存 6h |
| `gold-market-extra` | GLD/SLV 持仓 + DXY + 金银仓单 + 解读 + **伦敦金/银现价**（2026-08-22 补值，前端格子不再 '--'） | 读库优先（当日快照），未命中抓取并回写；xau_usd/xag_usd 走 precious-metals → 快照表 |
| `gold-news-sentiment` | 快讯情绪打分（利多/利空/中性 + 词表匹配） | 60s |
| `gold-move-attribution` | 异动归因（方向 + 情绪快讯 top3 + 宏观论据） | 无 |
| `gold-context` | 中长期 5 层论据（金银比/价格分位/TIPS/CFTC/基金跟踪）+ 解读 | CFTC 读 gold_cot_weekly；其余实时 |
| `gold-spread` / `gold-miner-spread` | 沪金内外盘价差 / 金矿股背离 | 实时 |
| `gold-vol-index` | 金价波动率指数：30 日已实现波动率（代理）+ 预留完整 GVZ（CBOE 方差复制） | 库（gold_pm_daily_snapshot.xau_usd）+ 实时盘中价补尾 |

### 2026-08-21 新增（API 全面打通，commit bfe3de9）

| 端点 | 数据 | 说明 |
|---|---|---|
| `gold-extra-history?metric=gsr/xau_usd/xag_usd/tips_10y/cftc_gold_net` | 快照表历史序列 | 与既有 gld/slv/dxy/au_wh/ag_wh 并列；cftc 列当前仅 1 条非空（周序列见 gold-cot-history） |
| `gold-cot-history?days=156` | CFTC 周持仓全历史 | 含 noncomm_long/short/net/open_interest/weekly_net_change/net_pct_in_window（列当前为空，分位由读取端现算） |
| `gold-snapshot?start_date&end_date&limit` | 快照表原始行（19 字段） | 默认最近 30 天，limit≤500，供运维/回溯 |

## 5. 口径说明（重要）

- **伦敦金/银/铂/钯**：USD/oz（FXCM 实时）；**上金所/沪金**：元/克（SGE push2 / SHFE 日线）
- **DXY**：FXCM 六币种官方权重 = 50.14348112 × EURUSD^-0.576 × USDJPY^0.136 × GBPUSD^-0.119 × USDCAD^0.091 × USDSEK^0.042 × USDCHF^0.036
- **金铜比（国内口径）**：沪金主力（元/克）÷ 沪铜主力（元/克=元/吨÷1e6），当前 ~9000 量级（1 克金 ≈ N 克铜）；**金油比（国内口径）**：沪金（元/盎司=元/克×31.1035）÷ INE SC 原油（元/桶）
- **分位**：金银比 3 年分位（FXCM 历史）；金铜/金油 90 日分位（SHFE/INE 日线现算）；价格分位 3 年（FXCM XAUUSD）
- 页面与晨报均标注口径，禁止混用

## 6. 已知限制（2026-08-21）

| 项 | 现状 |
|---|---|
| yfinance 限频 | **已三级降级（2026-08-22）**：矿业 ETF（GDX/GDXJ/SIL/SILJ）+ 债券 ETF + USDCNY/DXY 走 Yahoo→腾讯/gold-extra→`realtime_quote_cache` DB 兜底，页面不再空白；金铜/金油限频期仍走国内口径（SHFE/INE） |
| SLV 历史 | 仅 1 日（2026-08-21 起每日追加），走势图显示"历史数据积累中" |
| CFTC | 周频（周五数据周二发布），有 1-2 天延迟；分位窗口 ≥30 周才有效 |
| 周末新鲜度 | 快照 trade_date 超 1 天 → gold-market-extra 回落实时抓取并回写 |
| 快讯过滤 | 包含词 16 个 + 排除词（金融/银行/基金/金银花），可能漏判语义（如"利好"类需词表补充） |

## 8. 盘中实时刷新（2026-08-24）

| 层 | 行为 |
|---|---|
| `GET /api/v1/realtime/precious-metals` | 进程内 60s 短缓存（原 0.8s，为 1s 轮询保护上游）。命中返回 `_cached: true`，`timestamp` 保持首次拉取时间。不走快照优先，仍直连黄金价格网。 |
| 贵金属页 `page_precious.js` | 工作日 09:00–次日 03:00 视为活跃时段，`setInterval` 60s 重拉实时价；`document.hidden` / 切走 tab 暂停；顶栏「自动刷新中」徽标 + 数据时间；自动刷新失败静默，保留上次卡片。 |
| 主控台总览卡 | `page_dashboard.js` 的 `loadAggregator` 已随指数 30s 自动刷新一并拉贵金属，保持不改。 |
| composite `/gold-*` | 日频看板（30min/读库），不参与盘中 60s 刷新。 |

活跃时段简化口径：伦敦金近 24h，黄金 T+D 日盘 9:00–15:30 + 夜盘 21:00–2:30；统一按工作日 9:00–次日 3:00 刷，周末/其余时段不刷。

## 8.5 金价波动率指数（2026-08-24 新增，commit 507944f / 4f1cf7b）

**端点**：`GET /api/v1/composite/gold-vol-index`（可选 `?window=30`、`?chain_json=<urlencoded JSON>`）

**两种方法**：
| method | 触发 | 说明 |
|---|---|---|
| `realized_proxy`（默认） | 无 chain_json | 已实现波动率：对数收益二阶矩年化 `100·√(252·E[r²])`，输出 20/30/60 日 + EWMA(λ=0.94)；当前无期权链，作为 GVZ 代理 |
| `full_gvz` | 带 `chain_json` | 完整 CBOE VIX 方差复制法（`core/gold_vol_index.py`）：近月（T>7 天最短）/次月 → F=K+e^{rT}(C−P) → K0 → ΔK 规则 → σ²=(2e^{rT}/T)·Σ−(1/T)(F/K0−1)² → var30 线性插值 → GVZ=100·√σ²₃₀；含 Black-76 OTC 扩展（ATM+RR25+BF25 重构 smile） |

**实时补尾机制**：默认路径读 `gold_pm_daily_snapshot.xau_usd`（最近 65 日非空）后，若最新日期 < 今日则调 `realtime/precious-metals`（hf_XAU）追加今日盘中点，payload 的 `note` 标注「YYYY-MM-DD 为实时盘中价」，`data_as_of` 更新为今日。

**实现注意（重要）**：`build_gold_vol_index` 内含阻塞 httpx（实时补尾自调用 127.0.0.1:8000），**handler 必须 `asyncio.to_thread`**（若写 `async def` 直接同步调用会卡死 event loop——实测本端点曾因此长期返回旧值；同 a_share_market_dashboard 模式）。

**数据源现状（诚实标注）**：CBOE GLD 期权链无源 / Yahoo v7 options 被 crumb 拦截 / Tushare SHFE 期权无权限 → `gvz` 字段为 null，卡片显示代理值；一旦期权链可用（`chain_json` 接口已预留）自动切 `full_gvz`。

**文档 §7 数值示例验证**：单测用合成链对齐 F≈2502.35 / K0=2500 / σ1²=0.0356±0.001 / σ2²=0.0382±0.001 / GVZ≈19.21（公式本身与示例分别断言——文档示例 sum=0.000182 代入得 0.00532 系笔误，测试两者皆覆盖）。

## 9. 变更记录

- 2026-08-24 波动率指数数据修复：gold_pm_daily_snapshot 补写 8/22(4608.07)/8/23(4656.5)（FXCM 日线，先前缺失导致面板停在 8/20）；引擎加 `_append_intraday_spot` 实时补尾；修复 async handler 阻塞 httpx 自调用卡 event loop（to_thread）；实测 30 日 23.95%（含 8/24 盘中 4670.29）（commit 4f1cf7b）
- 2026-08-24 波动率指数上线：`core/gold_vol_index.py`（810 行，纯 math/bisect）+ composite 端点 + 单测 9 个（全量 500 passed）；贵金属面板「金价波动率指数」卡（比价卡后，静态 HTML + loadGoldVol + 刷新按钮，双 HTML）（commit 507944f / d6205a0）

- 2026-08-24 盘中刷新：`realtime/precious-metals` TTL 0.8s→60s（命中标 `_cached`）；贵金属页 1s 轮询改为活跃时段 60s + hidden 暂停 + 「自动刷新中」徽标
- 2026-08-22 实时缓存层：`realtime_quote_cache` 表 + `core/quote_cache.py`；gold-cross-ratios / gold-miner-spread 三级降级（Yahoo→腾讯→DB，source/fetched_at 如实标注）；gold-market-extra 补 xau_usd/xag_usd（precious-metals→快照表）；资金持仓卡伦敦金/银/金银比格子补实时值（commit 261290b）
- 2026-08-21 修复：金矿背离指数相关 false→true（新增 /web/history 端点，指数源 tushare→GDX/GDXJ，commit 49d1679）；gold-cross-ratios 矿业指数并发限流（Semaphore(2)+source=yahoo+shield）
- 2026-08-21 限频治理：yfinance 全局节流（1.5s 最小间隔）+ 429 指数退避（60s→15min 封顶、受限不打上游、缓存优先），_yf_rate 透出（commit 41b82ae）；金铜/金油国际口径恢复（HG=F 694.97 / CL=F 52.86）
- 2026-08-21 持久化第三批：快照表加 4 列（gsr/xau_usd/xag_usd/tips_10y），FXCM+TIPS 回填 933 行（2023-04~2026-08-20）、DXY 历史 891 行；gold-context 分位改读库（冷 1.9s / 热 16ms，note 标「库，N 样本」）；gold-extra-history dxy 读库（0.41s）；gold_pm_freshness 巡检（cron id=35，工作日 9:30，过期 3 交易日钉钉告警）（commit b5c9cf7）

## 7. 相关文档

- 表结构全量：`DATA_DICTIONARY.md`（§F gold_*）
- 服务架构：`ARCHITECTURE.md`（§6.x 贵金属专题链路）
- 看板方案与变更记录：`/root/.agim-workspaces/agim/PROJECTS/precious-dashboard-upgrade.md`
