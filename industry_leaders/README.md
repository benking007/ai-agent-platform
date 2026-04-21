# industry_leaders · 行业龙头股池子项目

> fin-data 子项目：维护"行业 → 龙头股"映射，作为投资策略的高优观察池数据源。

## ✨ 定位

- **手工 + 自动化** 双模式维护行业龙头档案
- **多源加权评分**：手工（100）、优品题材（70）、机构买卖（60）、红K线（50）、涨停池（40）、人气榜（30）
- 共用主库 `data/fin_data.db`，所有表名以 `industry_` 前缀，**不污染原有 schema**
- 暴露 REST API `/api/v1/industry-leaders` 与 CLI，对内通过 `strategy_adapter` 给现有策略增维

## 📁 目录结构

```
industry_leaders/
├── __init__.py           # 子包入口
├── schema.py             # 建表 SQL + init_tables()
├── store.py              # CRUD / 查询 / 历史轨迹
├── importer.py           # 自动归集（骨架，逐源待实现）
├── exporter.py           # JSON / CSV 导出
├── routes.py             # FastAPI 路由
├── strategy_adapter.py   # 给 strategies/ 调用的接口
├── cli.py                # 命令行
└── data/seed.json        # 示例龙头数据
```

## 🗄 数据模型

| 表 | 用途 |
|---|---|
| `industry_categories` | 行业分类（一级/二级/三级，code 唯一） |
| `industry_leaders` | 龙头池（含 tier/tag/source/score/start_date/end_date） |
| `industry_leader_history` | 升降级、入退池等变更轨迹 |

**tier**：1=绝对龙头，2=次龙头，3=候选
**tag**：`absolute` / `sub` / `candidate` / `fallen_angel`
**source**：`manual` / `yp_topic` / `eastmoney_org_trade` / `kline_stats` / `xuangubao_pool` / `sentiment_popular`
**listing**：`CN`（A 股/北交所，6 位代码） / `HK`（港股，**5 位**代码，前导零保留，如 `00700`、`06618`）。**美股不入池。** 唯一键为 `(industry_code, stock_code, listing, start_date)`，同一行业下 A/H 可并存。

## 🚀 快速开始

```bash
# 初始化表 + 导入示例数据
python3 -m industry_leaders.cli init
python3 -m industry_leaders.cli seed

# 查看半导体龙头
python3 -m industry_leaders.cli leader-list --industry BK0475

# 反查某只股票（默认 A+H 各匹配一次；仅港股加 --listing HK）
python3 -m industry_leaders.cli by-stock 300750
python3 -m industry_leaders.cli by-stock 06618 --listing HK

# 港股种子复用其他 pack 的 IND_* 行业，必须先跑过其依赖：
#   - hk_biomed       依赖 biotech_pharma（IND_BM_*）
#   - hk_cross_theme  依赖 ai_devices / robotics_automation / chip_semiconductor 等
# 推荐顺序：先一次性 seed 所有"产业 pack"，再 seed 港股 pack。
python3 -m industry_leaders.cli seed-pack biotech_pharma
python3 -m industry_leaders.cli seed-pack hk_biomed
python3 -m industry_leaders.cli seed-pack hk_cross_theme   # 小米/商汤/力劲/华虹H/舜宇等跨主题港股
python3 -m industry_leaders.cli leader-list --listing HK --limit 50

# 一次性建库：
for pack in chip_semiconductor ai_themes ai_devices robotics_automation \
            biotech_pharma hk_biomed hk_cross_theme \
            solar_pv ev_lithium_battery new_energy_equipment auto_intelligence \
            cyclical_materials; do
  python3 -m industry_leaders.cli seed-pack "$pack"
done

# 清理早期遗留行业（BK0438/BK0471/BK0475/BK0493/BK0735/BK1037，已被 IND_* 替代）
python3 -m industry_leaders.cli prune-legacy             # dry-run 预览
python3 -m industry_leaders.cli prune-legacy --apply     # 实际执行

# 导出 CSV
python3 -m industry_leaders.cli export --fmt csv > leaders.csv
```

> ⚠️ **港股 seed pack 没有自带 `INDUSTRIES`**，纯 `LEADERS`。如果只跑 `seed-pack hk_biomed` 而没先跑其依赖 pack，会产生孤儿龙头（`industry_code` 不在 `industry_categories`）。建议在生产环境通过上面的批量循环一次跑全部 pack。

## 📡 API 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/industry-leaders/categories` | 行业列表 |
| POST | `/api/v1/industry-leaders/categories` | 新增/编辑行业 |
| GET | `/api/v1/industry-leaders/categories/{code}?recursive=1&listing=CN` | 行业详情 + 在池龙头（recursive=1 递归汇总所有子行业；listing 过滤市场） |
| GET | `/api/v1/industry-leaders/leaders` | 龙头列表（支持 industry/tier/tag/active） |
| POST | `/api/v1/industry-leaders/leaders` | 新增龙头 |
| PATCH | `/api/v1/industry-leaders/leaders/{id}` | 升降级 / 改备注 / 改评分 |
| DELETE | `/api/v1/industry-leaders/leaders/{id}` | 退池（写 end_date） |
| GET | `/api/v1/industry-leaders/by-stock/{code}` | 反查某只票的龙头身份 |
| GET | `/api/v1/industry-leaders/leaders/{id}/history` | 变更轨迹 |
| POST | `/api/v1/industry-leaders/import?source=&date=` | 自动归集（all/yp_topic/org_trade/kline/xuangubao） |
| GET | `/api/v1/industry-leaders/export?fmt=json\|csv` | 导出 |

## 🔌 与现有架构的对接

1. `query_api.py` 启动时调用 `industry_leaders.init_tables()`，并 `app.include_router(routes.router)`
2. `sources.py` 注册 `SOURCE_INDUSTRY_LEADERS`，自动接入统一数据源体系
3. `strategies/` 通过 `strategy_adapter.enrich_with_leader_tag(...)` 给现有策略输出附加 `is_leader / leader_tier`，可作为加权信号

## 🧠 自动归集策略（importer.py）

> 当前为骨架，已留 `TODO` 标注实现要点。

| 来源 | 评分增量 | 触发条件 |
|---|---|---|
| 优品题材 `yp_topic` | rank 1: +30, rank 2: +20, rank 3: +10 | 板块每日 stocks |
| 机构买卖 `org_trade` | 每连续净买 1 日 +10 | 连续 ≥ 3 日净买 |
| 红K线 `kline_stats` | 30日红K线 top +20，30日涨幅 top +10 | 行业内排名 |
| 涨停池 `xuangubao_pool` | 连板天数 × 8 | limit_up / yesterday_limit_up |

累计 ≥ 120 升 `tier=2`，≥ 200 升 `tier=1`；连续 N 日未触发则降级。

## ⚠️ 免责声明

本子项目仅做数据归集与组织，不构成任何投资建议。
