# industry_leaders · 行业龙头股池子项目

> fin-data 子项目：维护"行业 → 龙头股"映射，作为投资策略的高优观察池数据源。

## 1. 定位

- **手工 + 自动化** 双模式维护行业龙头档案
- **多源加权评分**：手工（100）、优品题材（70）、机构买卖（60）、红K线（50）、涨停池（40）、人气榜（30）
- 共用主库 `data/fin_data.db`，所有表名以 `industry_` 前缀，不污染原有 schema
- 暴露 REST API `/api/v1/industry-leaders` 与 CLI，对内通过 `strategy_adapter` 给现有策略增维
- 前端 Web UI 中独立 tab "行业龙头"

---

## 2. 目录结构

```
industry_leaders/
├── __init__.py            # 子包入口，导出 init_tables / store 常量 / CRUD
├── schema.py              # 建表 SQL + init_tables() + 旧库迁移
├── store.py               # CRUD / 查询 / 历史轨迹 / normalize_stock / diff_pool
├── importer.py            # 自动归集 + 评分衰减 + 降级退池 + ST检测 + 共振入池 + 升格建议
├── exporter.py            # JSON / CSV 导出
├── routes.py              # FastAPI 路由（/api/v1/industry-leaders）
├── strategy_adapter.py    # 给 strategies/ 调用的便捷接口
├── backtest.py            # industry_leader_consensus 策略回测脚本
├── cli.py                 # 命令行工具（20+ 子命令）
├── data/seed.json         # 最初示例数据（已被 IND_* 体系替代）
└── seeds/                 # 按主题打包的种子数据模块
    ├── __init__.py         # AVAILABLE_PACKS 注册表 + load_pack()
    ├── chip_semiconductor.py     # 芯片半导体 (131 条)
    ├── ai_themes.py              # AI 应用/算力/光模块/存储 (216 条)
    ├── ai_devices.py             # AI 终端 (47 条)
    ├── robotics_automation.py    # 机器人/自动化/轻量化/工业母机 (141 条)
    ├── biotech_pharma.py         # 生物医药 (259 条)
    ├── hk_biomed.py              # 港股医药 HK (18 条)，依赖 biotech_pharma
    ├── hk_cross_theme.py         # 跨主题港股 HK (5 条)，依赖多个主题 pack
    ├── solar_pv.py               # 光伏全链 (146 条)
    ├── ev_lithium_battery.py     # 新能源车+锂电 (124 条)
    ├── new_energy_equipment.py   # 新能源设备 (66 条)
    ├── auto_intelligence.py      # 汽车智能化 (57 条)
    └── cyclical_materials.py     # 周期股大合集 (326 条)
```

---

## 3. 数据模型

### 3.1 表

| 表 | 用途 | 唯一键 |
|---|---|---|
| `industry_categories` | 行业分类（一/二/三级） | `code` |
| `industry_leaders` | 龙头池 | `(industry_code, stock_code, listing, start_date)` |
| `industry_leader_history` | 变更轨迹（入/退/升/降/衰减/pending） | 自增 id |

### 3.2 核心字段

| 字段 | 含义 | 取值 |
|------|------|------|
| `tier` | 龙头等级 | 1=绝对龙头 2=次龙头 3=候选 |
| `tag` | 标签 | `absolute` / `sub` / `candidate` / `fallen_angel` |
| `source` | 数据来源 | `manual` / `yp_topic` / `eastmoney_org_trade` / `kline_stats` / `xuangubao_pool` / `sentiment_popular` / `auto_consensus` |
| `listing` | 上市地 | `CN`（A 股/北交所，6 位代码） / `HK`（港股，5 位代码，前导零） |
| `score` | 综合评分 | 累加制，衰减 2/日（manual 豁免） |
| `start_date` | 入池日 | `YYYY-MM-DD` |
| `end_date` | 退池日 | `NULL`=在池 |

> **美股不入池。** 同一行业下 A/H 可并存。

### 3.3 索引

- `industry_leaders(industry_code, end_date)` — 按行业查在池龙头
- `industry_leaders(stock_code)` — 反向查询
- `industry_leaders(tier)` — 按等级筛选
- `industry_categories(parent_code)` / `industry_categories(level)` — 行业树遍历

---

## 4. seed pack 种子数据

当前共 **12 个 pack**，约 **290 个行业 + 1536 条龙头**（A 股约 1016 只去重 + 港股约 31 只去重）。

| Pack | 主题 | 行业数 | 龙头数 | 依赖 |
|------|------|--------|--------|------|
| `chip_semiconductor` | 芯片半导体 | 23 | 131 | — |
| `ai_themes` | AI 应用/算力/光模块/存储 | 45 | 216 | — |
| `ai_devices` | AI 终端 | 18 | 47 | — |
| `robotics_automation` | 机器人/自动化/轻量化/工业母机 | 36 | 141 | — |
| `biotech_pharma` | 生物医药 | 42 | 259 | — |
| `hk_biomed` | 港股医药 (HK) | 0 | 18 | `biotech_pharma` |
| `hk_cross_theme` | 跨主题港股 (HK) | 0 | 5 | 多个主题 pack |
| `solar_pv` | 光伏全链 | 28 | 146 | — |
| `ev_lithium_battery` | 新能源车+锂电 | 26 | 124 | — |
| `new_energy_equipment` | 新能源设备 | 10 | 66 | — |
| `auto_intelligence` | 汽车智能化 | 9 | 57 | — |
| `cyclical_materials` | 周期股大合集 | 53 | 326 | — |

> 港股 pack 没有自带 `INDUSTRIES`（纯 `LEADERS`）；必须先跑其依赖 pack 建行业。

### 一级行业 (12 个)

`IND_SEMI` · `IND_AI` · `IND_ROBOT` · `IND_AUTOEQUIP` · `IND_LIGHTWEIGHT` · `IND_MACHINE_TOOL` · `IND_BIOMED` · `IND_PV` · `IND_NEV` · `IND_NEE` · `IND_AIV` · `IND_CYC`

---

## 5. 出入池策略 SOP

### 5.1 入池

| 模式 | 触发 | 落地 |
|------|------|------|
| 手工入池 | seed pack 或 `POST /leaders` | `source=manual`，初始 score 人工赋值，**不会被自动衰减/降级/退池** |
| 自动加分 | 每日 `import` | 已收录标的按 source 加 score |
| 自动共振入池 | 池外标的 5 天内被 ≥2 个不同 source 命中且累计 ≥30 | 自动写入 `IND_EXT_AUTO`，`source=auto_consensus` |

各源单次加分：

| source | 增量 |
|--------|------|
| `yp_topic` | rank 1/2/3 → +30/+20/+10 |
| `org_trade` | rank 1–10/11–30/其他 → +15/+10/+5 |
| `kline_stats` | red30 → +10；chgPct → +8 |
| `xuangubao_pool` | 连板天数 × 8 |

### 5.2 tier 升降

```
score ≥ 200 → tier 1（绝对龙头, tag=absolute）
score ≥ 120 → tier 2（次龙头,  tag=sub）
其他        → tier 3（候选,    tag=candidate）

tier 1 score<200 → 降为 tier 2
tier 2 score<120 → 降为 tier 3
```

### 5.3 出池

| 触发 | 检测 | 实现 |
|------|------|------|
| ST / 退市 | 名称含 `ST` / `*ST` / `退` | `check_st_delist(date)` 强制退池 |
| 长期低分沉默 | score<60 且 60 天内无 history 事件 | `auto_demote_and_retire(date)` |
| 自动降级后退池 | tier 3 + 低分 + 沉默 | 同上 |
| 手工退池 | `DELETE /leaders/{id}` | 写 `end_date`，`tag=fallen_angel`，历史保留 |

> **manual source 默认豁免衰减/降级/退池。**

### 5.4 每日评分衰减

- 每交易日 score −2.0（`DECAY_PER_DAY`），不低于 0
- 同日重复调用自动跳过（幂等）

### 5.5 自动池升格

`IND_EXT_AUTO` 中高分标的，可通过 `suggest_promote_auto_pool()` 输出建议归类清单（提取 yp_topic 题材线索），人工确认后移入具体行业。

---

## 6. REST API 完整清单

前缀：`/api/v1/industry-leaders`

### 6.1 行业

| 方法 | 路径 | 参数 | 说明 |
|------|------|------|------|
| GET | `/categories` | `level`, `parent_code` | 行业列表 |
| POST | `/categories` | body: `{code, name, parent_code, level, source, description}` | 新增/编辑行业 |
| GET | `/categories/{code}` | `recursive=0\|1`, `listing=CN\|HK` | 行业详情 + 在池龙头；`recursive=1` 递归汇总子行业 |

### 6.2 龙头

| 方法 | 路径 | 参数 | 说明 |
|------|------|------|------|
| GET | `/leaders` | `industry`, `tier`, `tag`, `listing`, `active`, `limit`, `offset` | 多条件筛选 |
| POST | `/leaders` | body: `{industry_code, stock_code, stock_name, listing, tier, tag, source, reason, score, start_date, extra}` | 新增 |
| PATCH | `/leaders/{id}` | body: `{tier, tag, reason, score, extra}` | 升降级 / 改备注 |
| DELETE | `/leaders/{id}` | `end_date`, `note` | 退池 |
| GET | `/leaders/{id}/history` | `limit` | 变更轨迹 |
| GET | `/leaders/diff` | `from`, `to`, `industry`, `listing` | 区间池变化（added/removed/promoted/demoted/silent） |

### 6.3 反查

| 方法 | 路径 | 参数 | 说明 |
|------|------|------|------|
| GET | `/by-stock/{code}` | `listing`, `active` | 一只票被哪些行业收录为龙头 |

### 6.4 自动归集

| 方法 | 路径 | 参数 | 说明 |
|------|------|------|------|
| POST | `/import` | `source=all\|yp_topic\|org_trade\|kline\|xuangubao`, `date` | 触发完整流水线（decay → 加分 → ST 检测 → 降级/退池） |

### 6.5 导出

| 方法 | 路径 | 参数 | 说明 |
|------|------|------|------|
| GET | `/export` | `fmt=json\|csv`, `active=0\|1` | 全量导出 |

### 6.6 回测

| 方法 | 路径 | 参数 | 说明 |
|------|------|------|------|
| GET | `/backtest/consensus` | `start`, `end`, `industry`, `listing`, `top`, `watch`(逗号分隔), `summary=0\|1` | 跨日期回测 industry_leader_consensus，返回 daily_top + score_curve + diff_summary |

### 6.7 自动池升格建议

| 方法 | 路径 | 参数 | 说明 |
|------|------|------|------|
| GET | `/auto-pool/suggest` | `min_score`, `min_events` | IND_EXT_AUTO 中高分标的升格建议 |

---

## 7. CLI 命令清单

```bash
python3 -m industry_leaders.cli <子命令> [选项]
```

| 子命令 | 作用 | 关键选项 |
|--------|------|----------|
| `init` | 初始化表 | — |
| `industry-add` | 新增行业 | `code name --parent --level --source --description` |
| `industry-list` | 行业列表 | `--level --parent` |
| `leader-add` | 新增龙头 | `industry code name --listing --tier --tag --source --reason --score --start` |
| `leader-list` | 龙头列表 | `--industry --tier --tag --all --limit --listing` |
| `leader-remove` | 退池 | `id --end --note` |
| `by-stock` | 反查行业身份 | `code --all --listing` |
| `import` | 一键自动归集 | `date --no-decay --no-demote --no-st` |
| `decay` | 单独执行 score 衰减 | `date --decay` |
| `demote` | 自动降级 + 软退池 | `date` |
| `st-check` | ST/退市检测 | `date` |
| `diff` | 区间池变化对比 | `from_date to_date --industry --listing --summary` |
| `pool-review` | 升降级建议清单 | `--apply` |
| `auto-pool-review` | 自动池升格建议 | `--min-score --min-events` |
| `export` | 导出 JSON/CSV | `--fmt --all` |
| `seed` | 导入 data/seed.json | — |
| `seed-pack` | 导入主题种子 | `name`（如 `chip_semiconductor`） |
| `seed-list` | 列出可用 seed pack | — |
| `prune-legacy` | 清理早期 BK 行业 | `--apply --hard` |

---

## 8. 回测脚本

```bash
python3 -m industry_leaders.backtest 2026-03-01 2026-04-01 \
    --industry IND_PV --listing CN --top 20 \
    --watch 002371,300750,600519 \
    --summary
```

输出：
- `daily_top`：每日前 N 标的（stock_code/name/score/best_tier/sources/industries）
- `score_curve`：指定 watch 标的的综合分时间序列（含 `in_top` 标志）
- `diff_summary`：首尾日期池子变化摘要

---

## 9. 定时任务（cron 集成）

已在 `cron_store.SOURCE_COMMANDS` 注册：

| source_id | 用途 | 推荐 cron 表达式 |
|-----------|------|-----------------|
| `industry_leaders_daily` | 每日盘后跑 `import_all(today)`：decay → 加分 → ST 检测 → 降级/退池 | `30 16 * * 1-5` |
| `industry_leaders_weekly` | 每周输出升降级/退池建议摘要（dry-run，不改库） | `0 9 * * 1` |

通过 `POST /api/v1/cron/tasks` 创建：

```json
{"source_id": "industry_leaders_daily", "cron_expr": "30 16 * * 1-5", "label": "龙头池-每日", "enabled": true}
{"source_id": "industry_leaders_weekly", "cron_expr": "0 9 * * 1", "label": "龙头池-周维护", "enabled": true}
```

---

## 10. 与现有架构的对接

| 集成点 | 位置 | 说明 |
|--------|------|------|
| FastAPI 路由注册 | `query_api.py` | `app.include_router(industry_leaders_router)` |
| 启动时建表 | `query_api.py` @startup | `init_industry_leaders()` |
| 统一数据源 | `sources.py` | 注册 `SOURCE_INDUSTRY_LEADERS`，支持 dates/list/search/latest/get_by_id |
| 策略 | `strategies/strategies.py` | `run_industry_leader_consensus()`：龙头池 × 机构净买 × 红K线 × 涨停池 |
| 策略路由 | `strategy_routes.py` | `GET /api/v1/strategies/industry_leader_consensus` |
| 策略增维 | `strategy_adapter.py` | `enrich_with_leader_tag()` 给任意策略输出附加 `is_leader / leader_tier` |
| 前端面板 | `static/index.html` | "行业龙头" tab → `industry_leaders_snippet.{js,css}` |

---

## 11. 快速开始

```bash
# 初始化表
python3 -m industry_leaders.cli init

# 一次性建库（12 pack 全部 seed）
for pack in chip_semiconductor ai_themes ai_devices robotics_automation \
            biotech_pharma hk_biomed hk_cross_theme \
            solar_pv ev_lithium_battery new_energy_equipment auto_intelligence \
            cyclical_materials; do
  python3 -m industry_leaders.cli seed-pack "$pack"
done

# 清理早期遗留 BK 行业
python3 -m industry_leaders.cli prune-legacy --apply

# 查看某行业全量龙头
python3 -m industry_leaders.cli leader-list --industry IND_SEMI --limit 200

# 反查股票
python3 -m industry_leaders.cli by-stock 603501
python3 -m industry_leaders.cli by-stock 00700 --listing HK

# 每日盘后
python3 -m industry_leaders.cli import 2026-04-21

# 导出
python3 -m industry_leaders.cli export --fmt csv > leaders.csv
```

---

## 12. 免责声明

本子项目仅做数据归集与组织，不构成任何投资建议。
