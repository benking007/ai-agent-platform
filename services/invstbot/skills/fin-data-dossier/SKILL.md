---
name: fin-data-dossier
description: 综述类查询的**统一入口**——"看看 X" / "X 怎么样" / "X 基本面" / "X 有什么信号" / "今天有什么机会" 这类问法一律走本 skill。一次调用拿全套（对标 mx_data 体验，但走本地 fin-data 数据栈：免 API 配额、字段稳定、可控）。**9 个端点全部上线**：基础面 7 个（stock / market / industry / commodity / hk-stock / us-stock / fund-dossier）+ 策略层 2 个（**stock-signals 单股多策略信号雷达** / **market-strategy 大盘策略综述含多池共振池**）。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-dossier（综述类统一入口）

> **退役说明（2026-09-09）**：研究编排（`4c5e7fd` / `cd4acb2` / `cfe4723`）与 screen 模板（`de3e2a1`）已退役。本 skill 按单片手动调用使用；不得自称会自动编排。

**API 根地址**：默认 `http://localhost:8000`，可通过环境变量 `FIN_DATA_BASE_URL` 配置。

## 何时使用 / 路由表

| 用户问法关键词 | 调用端点 | 状态 |
|---|---|---|
| A 股个股综述（"茅台怎么样" / "看看 600519"） | `GET /api/v1/composite/stock-dossier?code=<6位>` | ✅ Phase 1 |
| A 股大盘综述（"今天行情" / "盘面怎么样" / "大盘 / 全市场"） | `GET /api/v1/composite/market-dossier` | ✅ Phase 1 |
| 行业 / 板块综述（"半导体怎么样" / "白酒板块"） | `/composite/industry-dossier?keyword=<名>` 或 `?ind=<申万code>` | ✅ Phase 2 |
| 商品 / 贵金属（"黄金最近怎么样" / "白银"） | `/composite/commodity-dossier?type=<gold\|silver\|platinum\|palladium>` | ✅ Phase 2 |
| 港股个股（"腾讯怎么样" / "00700"） | `/composite/hk-stock-dossier?code=<5位>` 或 `?ts_code=<XXXXX.HK>` | ✅ Phase 3 |
| 美股个股（"AAPL" / "苹果美股"） | `/composite/us-stock-dossier?symbol=<TICKER>` | ✅ Phase 3 |
| ETF / 公募基金（"沪深300ETF" / "易方达"） | `/composite/fund-dossier?code=<6位>` 或 `?ts_code=<XXXXXX.OF\|.SH\|.SZ>` | ✅ Phase 3 |
| **单股策略信号雷达**（"600519 信号" / "茅台多源命中" / "策略层看 X") | `/composite/stock-signals?code=<6位>&days=<N>` | ✅ Phase 4 |
| **大盘策略综述**（"今天有什么机会" / "多源共振股" / "市场策略" / "今日热门票池"）| `/composite/market-strategy?date=<YYYY-MM-DD>&top_n=<N>` | ✅ Phase 4 |
| **观察池事件日历**（"这些持仓未来两周有什么事件" / "观察池日历"） | `/api/v1/composite/watchlist-calendar?codes=<code1,code2>&days=14` | ✅ Phase 4 辅助 |

**全 9 端点上线**：所有综述/策略类问法都有对应 dossier；不要降级到妙想。

## 路由纪律（agent 必读）

1. **凡是"看看 X"/"X 综述"类问法 → 本 skill 第一候选**（覆盖综述类问法）。fin-data dossier 免 API 配额、字段稳定可控、本地直连。
2. **`mx_data` / `mx_search`（妙想）**：若环境提供妙想 MCP 且工具存在，仅可用于妙想独家数据（关系图谱 / 关联企业 / 高管经历 / 非上市公司）；否则略过。不得当成必然可用。
3. **精确单点查询**（"茅台 PE" / "茅台 2024 Q3 净利"）→ 走 atomic skill（`fin-data-stock-daily-basic` / `fin-data-fina-statement`），不要用 dossier（杀鸡用牛刀）。

---

## API 详细：stock-dossier（A 股个股）

```
GET /api/v1/composite/stock-dossier?code=<6位>&preset=basic|fundamentals|trading|full
GET /api/v1/composite/stock-dossier?code=<6位>&include=quote,research,announcements,...
```

**preset 选项**：

| preset | 字段 | 用途 |
|---|---|---|
| `basic`（默认） | quote + fundamentals + moneyflow_5d + announcements | 微信"看看 X"主力场景 |
| `fundamentals` | + financials + eps_forecast + research + **shareholders** | 估值深度分析 |
| `trading` | + research（无 financials/announcements） | 短线交易视角 |
| `full` | 全 9 字段（含 **shareholders**） | 综合分析 |

**字段说明**：
- `quote`：实时报价（腾讯接口）— 现价/涨跌/今开/高低/成交
- `fundamentals`：PE/PB/换手/市值 + ROE/营收同比/净利同比（最新一期）
- `moneyflow_5d`：最近 5 个交易日主力净流入累计（万元）
- `announcements`：最近 5 条巨潮公告 + URL
- `research`：最近 30 天研报评级分布 + 前 3 篇标题
- `eps_forecast`：未来 1-3 年机构一致预期 EPS
- `f10_summary`：通达信"公司概况"前 800 字（慢，独立 5s timeout）
- `financials`：最新一期三大表关键 12 字段
- **`shareholders`（历史快照）**：股东户数+十大股东/十大流通股东+股本；原采集已于 2026-09-04 停止，必须读取 `data_as_of/stale`，不得当作最新披露

**返回 schema**（节选）：
```json
{
  "code": "600519",
  "ts_code": "600519.SH",
  "preset": "basic",
  "quote": { "name": "贵州茅台", "price": 1272.86, ... },
  "fundamentals": { "pe": 19.33, "roe": 10.57, "tr_yoy": ..., ... },
  "moneyflow_5d": { "main_net_5d_wan": ..., "daily": [...] },
  "announcements": { "count": 5, "items": [...] },
  "_meta": {
    "generated_at": "...",
    "total_latency_ms": 1467.7,
    "sources": [{ "field": "...", "status": "ok|fail", "latency_ms": ... }],
    "failed_fields": ["moneyflow_5d"]  // 该字段降级（如上游 503）
  }
}
```

**性能**：basic preset 实测 ~1.5 秒（含 fina/indicator 慢的部分）；full preset ~3-5 秒。

---

## API 详细：market-dossier（A 股大盘）

```
GET /api/v1/composite/market-dossier?preset=basic|minimal
GET /api/v1/composite/market-dossier?include=indices,sector_top
```

**preset 选项**：
- `basic`（默认，6 字段）：indices + hsgt_north + sector_top + topics + sentiment + flash
- `minimal`：只 indices + sentiment

**字段说明**：
- `indices`：三大指数现价（上证/深证/创业板）
- `hsgt_north`：北向资金 top10 成交股（沪深合计）
- `sector_top`：申万一级行业 top5 涨幅 + top5 跌幅
- `topics`：当日热门题材（优品 yp_topic 最近 5 条）
- `sentiment`：本地五因子情绪分析（持有/观望/激进建议）
- `flash`：最近 10 条同花快讯（盘前/盘中要闻）
- **`breadth`（历史快照）**：`market_amount_stat` 原采集已于 2026-09-04 停止；仅可带 `data_as_of/stale` 引用，不再盘后更新

**返回 schema**：参考 stock-dossier `_meta` 同样结构。

**性能**：basic preset 实测 ~2.8 秒（含 sentiment 较慢的部分）。

---

## API 详细：industry-dossier（A 股行业，2026-06-06 Phase 2）

```
GET /api/v1/composite/industry-dossier?keyword=<中文名>&preset=basic|minimal
GET /api/v1/composite/industry-dossier?ind=<申万代码>          # 如 801081 或 801081.SI
```

**subject 解析**（keyword / ind 二选一）：
- `keyword=半导体` → 在申万 sector 列表里子串匹配，按"完全匹配 > 801* > 850*"排序取首；返回 `resolution.candidates` 给出备选 3 个
- `ind=801081` 或 `801081.SI` → 精准匹配；不存在返回 400

**preset 选项**：
- `basic`（默认，4 字段）：overview + trend_5d + leaders + topics
- `minimal`：只 overview + trend_5d

**字段说明**：
- `overview`：当日基础（pct_change / close / open / high / low / vol / amount / pe / pb / float_mv / total_mv）
- `trend_5d`：近 5 个交易日收盘 + pct + amount
- `leaders`：fin-data industry-leaders 池里按 name 模糊匹配，返回 top 10 leader（含 tier / tag）
- `topics`：最近 yp_topic 中 plate_name/parent_name 含关键词的 5 条

**性能**：basic preset 实测 ~0.5-5 秒（topics 字段最慢，与 yp_topic 缓存状态有关）。

---

## API 详细：commodity-dossier（贵金属，2026-06-06 Phase 2）

```
GET /api/v1/composite/commodity-dossier?type=gold|silver|platinum|palladium&preset=basic|minimal
```

**type 选项**：
| type | 国际盘 | 上金所合约 | 境内 ETF |
|---|---|---|---|
| `gold`（默认） | 伦敦金 hf_XAU | Au99.99 | 518880 黄金 ETF |
| `silver` | 伦敦银 hf_XAG | Ag(T+D) | 161226 白银 LOF |
| `platinum` | 铂金 hf_XPT | Pt99.95 | — |
| `palladium` | 钯金 hf_XPD | — | — |

**preset 选项**：
- `basic`（默认，4 字段）：realtime_intl + sh_spot_5d + peers + etf
- `minimal`：只 realtime_intl + peers

**字段说明**：
- `realtime_intl`：国际现货实时报价（黄金价格网）
- `sh_spot_5d`：上金所对应合约近 5 个交易日（元/克）
- `peers`：其它 3 个金属当前价对照
- `etf`：境内 ETF 当前快照（gold/silver only；其它品种字段返回 `no_etf_for_type`）

**性能**：basic preset 实测 ~0.7 秒。

---

## API 详细：hk-stock-dossier（港股个股，2026-06-06 Phase 3）

```
GET /api/v1/composite/hk-stock-dossier?code=<5位>           # 自动 zfill 补 0 + 加 .HK
GET /api/v1/composite/hk-stock-dossier?ts_code=<XXXXX.HK>  # 完整代码
```

**preset**：basic（全 4 字段）/ minimal（quote + fundamentals）

**字段说明**：
- `quote`：实时（走 hk/quote/realtime 独立通道）— close / open / high / low / change / pct_change
- `fundamentals`：fina/indicator 最新一期（营收同比 / 净利同比 / EPS / EPS-TTM / bps / 毛利率）
- `quote_5d`：近 5 个交易日日线（走 hk/quote/daily）
- `ggt`：是否在最近南向 ggt/top10 上榜 + 沪深两市净买金额

**数据路径**：`quote_5d` 只读本地 `market_daily_kline`，不调用 XTick 或新增上游；本地无数据时字段返回 `available=false` 并进入 `failed_fields`。`quote` 字段仍走 realtime 接口。

**性能**：basic preset 实测 ~0.8 秒（quote_5d 命中限频时整体仍 ~1.2 秒）。

---

## API 详细：us-stock-dossier（美股个股，2026-06-06 Phase 3）

```
GET /api/v1/composite/us-stock-dossier?symbol=AAPL
```

**preset**：basic（全 3 字段）/ minimal（quote + fundamentals）

**字段说明**：
- `quote`：us/quote/daily 最新一行（与 quote_5d 共享同一次 HTTP，靠 in-flight 去重）
- `fundamentals`：us/fina/indicator 最新季报（营收同比 / 毛利同比 / 净利同比 / EPS / ROE_avg / ROA / 净利率）
- `quote_5d`：近 5 个交易日

**注意**：本接口走 Tushare（盘后日 K）。盘中/日线行情走 `fin-data-us-quote`；勿路由 `ash-us-daily-momentum-report`（本仓不存在）或 finnhub（通道未配置）。

**性能**：basic preset 实测 ~2.2 秒。

---

## API 详细：fund-dossier（ETF / 公募基金，2026-06-06 Phase 3）

```
GET /api/v1/composite/fund-dossier?code=510300             # 6 位自动猜后缀
GET /api/v1/composite/fund-dossier?code=001186             # OF 场外
GET /api/v1/composite/fund-dossier?ts_code=510300.SH       # 完整代码
```

**自动后缀解析规则**：
- `5XX` / `588` 开头 → `.SH`（SH ETF）→ 试 `.OF` 兜底
- `15` / `16` 开头 → `.SZ`（SZ ETF / LOF）→ 试 `.OF` 兜底
- 其它 → 直接 `.OF`
- 通过 fund/nav 探测确认 ts_code 真实存在

**preset**：basic（全 4 字段）/ minimal（info + nav_5d）

**字段说明**：
- `info`：ETF 走 etf/basic（管理人 / 跟踪指数 / 上市日 / 管理费率）；OF 当前无 ts_code 过滤的 basic 接口，仅占位
- `nav_5d`：近 5 个净值（unit_nav / accum_nav / adj_nav）
- `portfolio`：最近一期持仓 top 12（symbol / mkv / stk_mkv_ratio）
- `manager`：当前在任经理（name / edu / begin_date / 简历前 200 字）

**性能**：basic preset 实测 ~0.5 秒。

---

## 字段级降级行为

任一上游 503 / timeout（默认 6 秒）/ 异常 → 该字段返回：
```json
{
  "error": "Server error '503 ...'",
  "source": "aspd/moneyflow/daily120",
  "status_code": 503,
  "latency_ms": 250.0
}
```

dossier 整体仍 200。`_meta.failed_fields` 列出所有降级字段名，方便 caller 决定是否补查。

**常见上游故障对照**：
- `aspd/moneyflow/*` 失败 → push2/push2his 在大陆住宅 IP 偶发风控（已知问题）
- `aspd/f10` 失败 → 通达信 TCP 7709 暂时连不上（mootdx 会自动重连重试一次）
- `tushare/*` 失败 → token 限频 / 接口 schema 变了 / 节假日无数据

---

## 步骤（agent 调用纪律）

1. 解析用户意图 → 选 subject 类型 → 查路由表选端点
2. 路由判断：
   - **A 股个股**：6 位 → stock-dossier
   - **大盘 / 全市场** → market-dossier
   - **行业关键词**（半导体 / 白酒 / 新能源 / 银行...）→ industry-dossier `?keyword=`
   - **贵金属**（黄金 / 白银 / 铂金 / 钯金）→ commodity-dossier `?type=`
   - **港股**（5 位 / 腾讯 / 美团 ...）→ hk-stock-dossier `?code=`
   - **美股**（AAPL / TSLA / 苹果美股 ...）→ us-stock-dossier `?symbol=`
   - **基金 / ETF**（6 位基金代码 / 沪深300ETF / 易方达 ...）→ fund-dossier `?code=`
3. 默认调 `preset=basic` 即可；用户问得更深（"详细看看 / 给我全部"）→ `preset=full`（仅 stock 支持）
4. 返回后**先看 `_meta.failed_fields`**：有降级字段就在回复里跟用户说一句"X 项当前不可用"
5. **不要把整个 JSON dump 给用户**，按字段做摘要（"现价 1272，PE 19；最近 5 日主力净买 X 亿；近期公告：分红/股权激励/..."）
6. industry-dossier 返回的 `resolution.candidates` 如果只匹配到 L3（850xxx）而用户原意是 L1/L2，提示一下让用户用 `?ind=` 显式选申万代码
7. hk-stock-dossier 的 `quote_5d` 字段经常因 Tushare hk_daily 1次/分钟 限频而 fail，不影响其它 3 字段——回复时如 quote_5d 不可用就跳过 5 日走势那段即可

## 限制

- Phase 1 只有 2 个端点。其它 subject 等 Phase 2/3 或临时降级走其它 skill
- 单字段超时 6 秒（_fetchers.py 默认），整体 dossier 端点 fastapi 默认无超时
- 字段语义按品类自然命名，不强行统一 schema（caller 按需读字段）
