# myfund 净值估算口径（2026-08-31 重写）

> 本文是 `app/fund_estimate.py` 的完整行为说明，覆盖策略路由、时间锚定、数据源与兜底链。
> 维护要求：任何估算逻辑改动后必须同步本文与 `run_tests.sh` 对应单测。

## 1. 总原则

- **公募基金数据以 iFund（:8003）为主源**：详情、类型、季度持仓、净值。
- **估算永远锚定「最近交易日」**，非交易日不返回空/降级，基于最近交易日行情估算。
- **ETF 联接血缘优先**：命中 `fund_etf_linkage` 且场内 ETF 行情可用 → 一律用 ETF 二级市场涨幅 × 0.95 估算，优先级高于 equity/sector/gold。
- 数据源失败时 `est=null`，**不抛错**（`estimate()` 全异常兜底返回 `empty_estimate`）。

## 2. 策略路由（`classify_strategy`）

按输入（名称/类型/基准/持仓/仓位）判定九类：

| 策略 | 判定依据 | 估算口径 |
|------|----------|----------|
| `passive` | 被动指数基金（含联接） | 指数日涨幅 × 仓位系数 |
| `gold` | 黄金类（名称/类型含黄金） | 金价涨跌（见 §4） |
| `qdii` | QDII（只扫名称/类型，**禁止扫基准**——基准含「恒生×10%」的 A 股基金会误判） | 对应市场指数/汇率 |
| `enhanced` | 指数增强 | 指数涨幅 + α 近似 |
| `sector` | 行业主题基金 | 申万行业指数加权 |
| `equity` | 主动权益（股票仓位高） | 持仓穿透加权（股票 + 行业指数） |
| `fof` | 基金中的基金 | 子基金估算递归（`depth` 控制） |
| `bond` | 债券型 | 债券指数/利率 |
| `money` | 货币型 | 近似 0 / 万份收益 |

### ETF 联接血缘（etf_linkage，最高优先）

```
iFund /api/fund/{code}/linkage（fund_etf_linkage 表）→ 命中（high/medium）
  → 腾讯 qt 场内 ETF 实时涨幅 etf_chg
  → est = etf_chg × 0.95（联接基金 ≈ 95% 仓位）
  → confidence 0.9，note「跟踪 ETF 实时价估算」
```

- 血缘表来源：`scripts/backfill_etf_linkage.py`（名称公司 + 指数关键词匹配 + benchmark 交叉，**勿用 fund_holdings**——联接基金季报披露穿透股票/债券，不含目标 ETF）。
- 当前规模：2215 只扫描、1000 只匹配（high 943 / medium 57）。
- 无行情（腾讯失败/日期错乱）→ 降级回原策略。
- 血缘命中后 `strategy = "etf_linkage"` 覆盖 equity/sector/gold/qdii 判定。

## 3. 时间锚定（最近交易日口径）

**锚点来源**：iFund `trade_dates` 表 `MAX(trade_date) WHERE <= 今天`，暴露为 `GET /api/trade-dates/latest`。

- 工作日盘中：锚点 = 当日 → 用当日实时行情。
- 盘后 / 周末 / 节假日：锚点 = 最近交易日 → 用最近交易日行情估算（**不再返回空**）。
- `_date_matches_trade_anchor(d, latest)`：行情日期校验从「==今天」改为「==最近交易日」；`latest` 获取失败时退回「==今天且工作日」。

## 4. 黄金类规则

| 场景 | 规则 |
|------|------|
| 名称含「上海金」 | 黄金 T+D（`gds_AUTD`） |
| 其他黄金 | 上金所现货 AU9999 |
| QDII/伦敦金/全球（名称判定） | 伦敦金实时（外盘） |
| **T+D 夜盘价** | **一律拒绝**（update_time 21:00–02:30/凌晨）：用 15:30 收盘缓存 |
| 非交易时段无金价 | 回落 `nav_bundle.change_pct`（最近交易日实际净值涨幅），`gold_actual_fallback=true`，标注「非交易时段·最近交易日实际涨幅」 |

**T+D 15:30 分时锚定**：`_TD_CLOSE_CACHE`（进程内 date→15:30 收盘涨幅）+ `_parse_hms` 识别夜盘快照；`gold_close_cache` 表（默认 MySQL；`DB_ENGINE=sqlite` 回滚时同一表名）持久化：交易日成功时 upsert，非交易日实时失败读库兜底（曾因 push2 周末快照 date 错乱返回旧价 965，故落库防污染）。严格模式下写入路径经 `_num()` 拒绝 `''`/`nan`/`inf`，无效值存 NULL。

## 5. 净值序列与区间收益

- `load_nav_history`：iFund `/api/fund/{code}/nav`（`unit_nav`/`accum_nav`/`adj_nav` 三净值）。
- 区间收益优先 `adj_nav` 序列（≥2 点）；C = `accum - unit` 直接计算，不再依赖 Tushare 补拉。
- iFund 滞后一天时（Tushare 有更新交易日）：补最新缺失点进序列，保证基准日对齐平台（002963 3m/6m/12m 逐位对齐天天基金）。
- 日涨幅口径 = **单位净值**（`unit_nav`）；iFund 无 unit 序列时用 Tushare `fund/nav` limit=8 重算。

## 6. 数据源与兜底链

| 数据 | 主源 | 兜底 | 失败表现 |
|------|------|------|----------|
| 详情/类型/持仓 | iFund `/api/fund/{code}`、`/holdings?limit=200` | — | 按 iFund 返回的最新季度记录估算 |
| 净值序列 | iFund | Tushare `fund/nav` limit=8（**.OF 铁律**） | source=ifund，缺最新点 |
| 分红 C | accum−unit | Tushare `fund/div` | total_div=None |
| 场内 ETF 行情 | 腾讯 qt（sh/sz 前缀：5→sh、1→sz） | — | 血缘策略降级 |
| 指数日线（beta 回归） | Tushare `index/quote/daily`（000300.SH） | — | error_stats=None，估算照出 |
| 黄金 | 上金所/腾讯 push2 | gold_close_cache / 实际涨幅兜底 | 见 §4 |

Tushare 调用全部经 fin-data（:8000）代理；`fund/nav` 已接入 fin-data `data_mirror`（MySQL 永久镜像，read-through + 限流回退快照），生产常用基金 0 远程调用。

## 7. 缓存与刷新

- **估算缓存 TTL**：A 股周一至周五 9:30–11:30、13:00–15:00 为 90 秒；午休、收盘后、周末及轻量节假日列表为 3600 秒。净值缓存 `NAV_STALE_SECONDS` 仍为 3600 秒。
- **行情进程缓存**：`FundDataClient.realtime_quotes()` 按去重排序后的 symbols 元组缓存 3 秒；`clear_realtime_quotes_cache()` 可供测试或热切换清空，返回结果会复制以避免调用方注入行业行情时污染缓存。
- **基金刷新去重**：`refresh_fund_rows()` 使用进程级 `_REFRESH_RUNNING`，同一时刻已有刷新任务时返回 `skipped=true`，由下一轮 3 秒轮询再次触发。

## 8. 估算输出契约

```
{
  "est_change_pct": float|null,   // 估算涨跌幅
  "confidence": float,            // 置信度（血缘 0.9）
  "strategy": "etf_linkage|gold|...",
  "note": "跟踪 ETF 实时价估算|非交易时段·最近交易日实际涨幅|...",
  "disclaimer": "...",            // 估算免责
  "nav_date": "YYYY-MM-DD",       // 锚定最近交易日
}
```

前端 `EstimateHover` 展示；`resolveEstNote` 依策略给出时间说明。
