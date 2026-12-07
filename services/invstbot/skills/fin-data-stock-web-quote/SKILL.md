---
name: fin-data-stock-web-quote
description: >-
  查询股票综合行情 + 基本面 + **分析师一致预期 / 目标价 / 评级**——通过 yfinance（Yahoo Finance 非官方 API）补 Tushare 港股/美股
  fina/indicator 偶尔限频或字段空的缺口。当用户问「美图 / 腾讯 / AAPL 的目标价」「机构评级」「前向 PE / EPS」
  「52 周高低」「股息率」「beta」时使用。**支持港股和美股**，A 股建议优先用 fin-data-fina-indicator + fin-data-aspd-eps-forecast。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-stock-web-quote（yfinance Yahoo Finance fallback）

## 何时使用

✅ Tushare 港股 / 美股 fina/indicator 返回空 / 超 1 次/分钟限频，需要兜底基本面
✅ 用户要 **分析师一致目标价 / 共识评级 / 前向 PE/EPS** — 这些 Tushare 港股都没有
✅ 用户要 **52 周高低 / 股息率 / beta** — 同样 Tushare 港股缺
✅ 个股长期价值分析（目标价 vs 现价 = 隐含上涨空间）

❌ A 股：用 `fin-data-fina-indicator`（已经很全）+ `fin-data-aspd-eps-forecast`（同花顺一致预期，比 Yahoo 更准）
❌ 盘中实时报价：用 `fin-data-realtime-quotes`（腾讯接口快且免节流）

## API

```
GET /api/v1/web/quote?symbol=<sym>&market=<HK|US|auto>
```

**参数**：

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `symbol` | string | 必填 | 港股：`1357` / `01357` / `1357.HK` 都接受；美股：`AAPL` |
| `market` | string | `auto` | `HK` / `US` / `auto`（auto: 数字开头视为港股） |

**返回**（成功时）：

```json
{
  "success": true,
  "symbol": "1357.HK",
  "source": "yfinance",
  "currency": "HKD",
  "longname": "Meitu, Inc.",
  "price": 4.72,
  "prev_close": 4.68,
  "change_pct": 0.85,
  "market_cap": 21100000000,
  "trailing_pe": 26.5,
  "forward_pe": 17.0,
  "trailing_eps": 0.178,
  "eps_forward": 0.277,
  "target_mean": 6.80,
  "target_low": 5.20,
  "target_high": 8.50,
  "n_analysts": 12,
  "recommendation": "buy",
  "week52_high": 12.56,
  "week52_low": 4.10,
  "dividend_yield": 0.021,
  "beta": 1.45,
  "_cached": false,
  "_cache_age_h": 0.0,
  "_stale": false,
  "_fetched_at": "2026-06-12T17:23:11+08:00"
}
```

**关键字段**：
- `target_mean / target_low / target_high` — 机构一致目标价（**Tushare 港股没有**）
- `recommendation` — `buy/hold/sell/strong_buy/strong_sell` 评级
- `forward_pe / eps_forward` — 前向 PE/EPS（预测）
- `week52_high/low` — 52 周高低位（看回撤百分比用）
- `n_analysts` — 覆盖分析师数量（共识强度）

## 限制与节流（重要）

Yahoo Finance 对**非官方 API 严格限频**。本服务内置三层保护：

1. **5 秒节流**：进程级最小调用间隔
2. **24 小时 SQLite 缓存**：每个 symbol 24h 内复用
3. **熔断机制**：连续 3 次 429 → 30 分钟冷却期，期间所有请求返回 stale 缓存

**实战行为**：
- 首次问某 symbol → 上游拿 → 落 sqlite cache
- 同 symbol 24h 内再问 → 秒回 cache（`_cached: true`）
- 上游限频时 → 返回 stale cache + `_stale: true` 警示
- 第一次部署时如果 Yahoo 正在限频，会返回 `error: rate_limited`，等几分钟自动恢复

**字段含义对照**：

| 字段 | Tushare 港股 | yfinance |
|---|---|---|
| 实时价 | hk/quote/realtime（**1 次/分钟限频**） | ✅ 无限频（24h 缓存） |
| 营收 / 净利 / 同比 | hk/fina/indicator | ❌ 不提供 |
| 毛利率 | hk/fina/indicator | ❌ 不提供 |
| 基本 EPS / 稀释 EPS | hk/fina/indicator | ❌ 不提供 |
| **EPS-TTM** | hk/fina/indicator | ✅ trailing_eps |
| **前向 EPS** | ❌ | ✅ eps_forward |
| **PE-TTM** | 自算（price/EPS） | ✅ trailing_pe（口径已检验对照） |
| **前向 PE** | ❌ | ✅ forward_pe |
| **机构目标价** | ❌ | ✅ target_mean/low/high |
| **机构评级** | ❌ | ✅ recommendation |
| **52 周高低** | ❌ | ✅ week52_high/low |
| **股息率** | hk/fina/indicator 偶尔 | ✅ dividend_yield |
| **市值** | hk/quote/daily 不直给 | ✅ market_cap |
| **beta** | ❌ | ✅ beta |

## 已集成到 dossier

`fin-data-dossier` 的 `hk-stock-dossier` 在 Tushare hk/fina/indicator 返回空时**自动 fallback** 到本服务。Caller 可以从 `_source` 字段判断走的是哪条路径。

## 步骤

1. 用户问港股/美股基本面、目标价、评级 → 调本接口
2. 看 `_cached`、`_stale` 字段判断数据新鲜度：
   - `_cached=true, _stale=false`：24h 内缓存，安全
   - `_cached=true, _stale=true`：上游失败，旧数据兜底，结论需谨慎
   - `_cached=false, _stale=false`：刚拿的新数据
3. 失败时返回 `success: false`，多见于 Yahoo 限频或 symbol 不存在
4. 单次响应时间：缓存命中 < 10ms，上游成功约 1-3 秒

## 已知限制

- 港股 / 美股全覆盖；A 股不在本接口范围（Yahoo 不收）
- 香港 OTC / 边缘小盘股 Yahoo 也可能不覆盖
- 数据更新频率：盘中数据约 15 分钟延迟（Yahoo 公开数据特性）
- 财务报表期数据（季报 / 年报详细）请用 `tushare/hk/fina/indicator`，yfinance 只给汇总
