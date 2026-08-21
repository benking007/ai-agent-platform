# 债券数据专题（BOND_PM）

> 更新：2026-08-21。覆盖债券看板的数据字典、采集链路、复合端点、口径与已知限制。
> 相关页面：dashboard「债券看板」。

## 1. 定位

债券模块是 dashboard 债券页的数据底座：把**问财额度受限**的中债即期 / DR007 / 政策利率
持久化到 fin-data MySQL，形成每日快照；复合端点读库优先（问财全空才回落库），前端不空白。
美债 / Shibor / LPR / 国债期货走 Tushare，无额度问题，不依赖本表回退。

**本批不包含**：沪深 300 PE、信用债 AA+（源已确认不可得）。

## 2. 数据字典（1 张新表，2026-08-21）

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
- 读取：`/api/v1/composite/bond-overview` 问财全空时读库最新行填 `cn_curve` / `funding`（note 标「库，trade_date」）
- 巡检：`crawl/crawl_bond_freshness.py`（`bond_freshness`，工作日 9:30）；MAX(trade_date) 落后最近 3 个交易日钉钉告警
- 晨报：`crawl/crawl_bond_daily_brief.py` 有当日行用库，无则 overview

## 3. 采集链路

```
问财 / Tushare / web/quote
        │
        ▼
/api/v1/composite/bond-overview  ──工作日 8:40──► crawl_bond_daily.py ──► bond_daily_snapshot
        │                                                              ▲
        └──问财全空──► 读库最新行 ──────────────────────────────────────┘
```

- 采集窗口选工作日 8:40：问财额度约 0 点重置，晨间充足
- 问财当日额度用尽：overview 不伪造；库有则 note 标「库」；库空则 `_degraded` + 24h stale 文件回退
- 采集脚本也可 `--from-stale` 用 `data/bond_stale_cache.json` 验证字段映射

## 4. 复合端点清单（/api/v1/composite/）

| 端点 | 数据 | 缓存/读库 |
|---|---|---|
| `bond-overview` | 中债曲线 / 美债 / Shibor / LPR / 期货 / ETF / 汇率 / 资金 | 成功 30min；问财空 → 读 `bond_daily_snapshot`；库也空才 stale |
| `bond-curve` | 中债 / 美债曲线 + 1 年 / 3 年前对比 | 成功 30min（本批不改读库） |
| `bond-spreads` | 期限利差 + 中美 10Y | 成功 30min（本批不改读库） |
| `bond-summary` | 数据形势总结（8 块规则解读：利率/曲线/资金/TIPS/期货） | 复用 bond-overview 缓存派生，不重复采集 |
| `bond-news-sentiment` | 债市快讯情绪 | 独立缓存 |

## 5. 口径说明

- **中债即期**：问财指标名「国债收益率:N年」，单位 %
- **美债 / TIPS**：Tushare `us-tycr` / `us-trycr`，Treasury T+1
- **DR007**：银行间质押式回购 7 天；`drift_bp` = (DR007 − 7 天逆回购) × 100
- **trade_date**：优先中债 10Y 的 date，不是采集时钟

## 6. 已知限制（2026-08-21）

| 项 | 现状 |
|---|---|
| 问财日额度 | 实测「今日次数已用完」后中债 / DR007 全空；依赖 8:40 采集窗口 + 读库 |
| 沪深 300 PE | 源不可得，不在本批 |
| 信用债 AA+ | 源不可得，不在本批 |
| `cn_10y_hist` / `dr007_hist` | 快照表不存序列；问财空时 hist 仍空（不伪造） |
| 周末新鲜度 | 工作日才采集；MAX(trade_date) 落后 3 个交易日才告警 |

## 7. 相关文档

- 表结构全量：`DATA_DICTIONARY.md`（§G bond_*）
- 贵金属对照链路：`GOLD_PM.md`
