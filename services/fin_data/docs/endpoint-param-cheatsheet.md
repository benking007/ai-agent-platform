# fin-data 端点参数速查表

> 写这个文档是因为 fin-data 端点参数命名跨子系统不统一（symbols / code / ts_code / type / products 各路都有，
> 沿用了各自上游数据源的原生字段名）。每次写脚本或手动 curl 前先查这张表，能 100% 避免参数名拼错。
>
> 一句话规则：**先来这里查，不要凭记忆调**。
>
> 更新约定：新增端点时，把参数行追加到对应表里。

---

## 🔴 基金净值估算铁律（截至 2026-06-16 已犯 2 次，规则一律走 top10 加权）

**任何主动 / 主题 / 混合基金估算当日净值变动**：

```
NAV Δ ≈ Σ(top10 个股权重% × 个股当日涨跌幅%) / 100
        + (1 - top10权重和) × 0%   ← 剩余视为现金 + 二档股
```

**步骤**：
1. `GET /api/v1/tushare/fund/portfolio?ts_code=XXX.OF&limit=15` 拿最新 top10 + stk_mkv_ratio
2. `GET /api/v1/realtime/quotes?symbols=...` 拿每只 top10 当日涨跌
3. 加权求和

**绝对禁止**：用"主题词 + 单一指标"线性外推（金银珠宝 ≠ 跟伦敦金，科技基金 ≠ 跟纳指）。

**历史踩坑**：
- 2026-06-04: 002207 前海开源金银珠宝 → 我用伦敦金 +0.74% 估 +1%，top10 加权实际 -2.41%，偏差 3.5pp
- 2026-06-16: 001302 前海开源金银珠宝 → 我用伦敦金 +0.87% 估 +¥312，top10 加权实际 -¥780（差 ¥1,092 / -1.25% NAV）
  - 主因：盛达资源 -10% 跌停（占比 8.29%），紫金 / 山金国际 / 西部黄金集体调整
  - 印证 corr(001302, hf_XAU) 仅 0.05

**适用范围**：
- ❌ 错: 主题型基金（金银珠宝 / 科技 / 医药 / 消费等）走单一指标
- ✅ 对: 纯指数基金（中证500 / 创业板50 等）锚对应指数 ±0.3pp 误差可接受
- ✅ 对: 实物商品 ETF 锚商品现货（黄金 ETF 锚 **AU99.99** 上金所现货，不是伦敦金）
- ⚠️ QDII：净值 T+1/T+2 滞后，估算锚海外 T-1 收盘 + USDCNY

参考 memory: `feedback_fund_nav_estimation.md`。

---

## 命名惯例（理解后大部分能猜对）

| 参数族 | 何处用 | 格式 | 示例 |
|---|---|---|---|
| `symbols` | 腾讯系实时（`/realtime/quotes` 等） | 前缀+裸码，逗号分隔 | `sh000001,sz000426,hk00700` |
| `ts_code` | Tushare 全家（`/tushare/*` 100+ 端点） | 裸码+后缀 | `000426.SZ`, `00700.HK`, `001302.OF` |
| `code` | composite dossier 系（自动解析） | 纯裸码 | `001302`, `600519` |
| `code` + `ts_code` 双参数 | 部分 dossier（兼容） | 二选一即可 | — |
| `symbol` | 单数版（`/web/quote`, `us-stock-dossier`） | 单个标的 | `AAPL` |
| `type` | 商品类 | 枚举值 | `gold` / `silver` / `platinum` / `palladium` |
| `products` | 贵金属盘口（`/realtime/precious-metals`, `/realtime/sge`） | 多产品枚举 | `XAU,XAG` |
| `codes` | 多基金/多观察（`/composite/fund-overlap`, `/composite/watchlist-calendar`） | 多个裸码 | `001302,014156` |

## 高频端点参数速查

### 行情快价

| 端点 | 参数 | 备注 |
|---|---|---|
| `GET /api/v1/realtime/quotes` | `symbols`（推荐）／ `codes`（别名，2026-06-16 起兼容） | 腾讯接口，A 股+港股+指数 |
| `GET /api/v1/realtime/precious-metals` | `products` | 默认全部贵金属 |
| `GET /api/v1/realtime/sge` | `products` | 上金所 |
| `GET /api/v1/aspd/quote/realtime` | `ts_code` | 通达信五档；ts_code 必须带后缀 |
| `GET /api/v1/web/quote` | `symbol`, `market`, `source` | yfinance；单标的 |

### Composite dossier（综述）

| 端点 | 主参数 | 备注 |
|---|---|---|
| `/composite/stock-dossier` | `code` | A 股个股，纯裸码 |
| `/composite/market-dossier` | （无） | 大盘整体 |
| `/composite/industry-dossier` | `keyword` 或 `ind` | 申万行业 |
| `/composite/commodity-dossier` | `type=gold/silver/...` | **不要写 `subject`** |
| `/composite/hk-stock-dossier` | `code` 或 `ts_code` | 两个都接 |
| `/composite/us-stock-dossier` | `symbol` | 美股用单数 |
| `/composite/fund-dossier` | `code` 或 `ts_code` | **`code=001302` 不带后缀** |
| `/composite/fund-overlap` | `codes` | 多基金 |
| `/composite/gold-spread` | `trade_date` | 沪伦金价差 |
| `/composite/gold-context` | `window_years`, `fund_code` | 黄金 5 层论据 |
| `/composite/gold-vol-index` | `window`（默认 30）, `chain_json`（urlencoded，可选） | 金价波动率指数：默认 realized_proxy，带 chain_json 走完整 GVZ |
| `/composite/stock-signals` | `code` 或 `ts_code`, `days`, `sources` | 单股信号雷达 |
| `/composite/market-strategy` | `date`, `top_n` | 大盘策略综述 |
| `/composite/watchlist-calendar` | `codes` | 多观察 |

### Tushare 系（统一 `ts_code`）

所有 `/api/v1/tushare/*` 端点（200+ 个）都用 `ts_code`，格式 `<裸码>.<市场后缀>`：

- A 股：`000426.SZ` / `600519.SH`
- 港股：`00700.HK`
- 美股：`AAPL`
- 基金：`001302.OF`

辅助参数：`trade_date` / `start_date` / `end_date`（格式 `YYYYMMDD`，无横杠）、`fields`（投影）、`limit`。

### 策略观察池

| 端点 | 参数 | 备注 |
|---|---|---|
| `/strategies/org_consensus` | `date`, `top` | |
| `/strategies/popular_org` | `date`, `top_popular`, `top_org` | |
| `/strategies/topic_leaders` | `date`, `max_topics`, `stocks_per_topic` | |
| `/strategies/emo_strength` | `date` | |
| `/strategies/industry_leader_consensus` | `date`, `industry`, `listing`, `top_org`, `top_kline`, `limit` | |
| `/strategies/flash_driven` | `date`, `keywords`, `max_flashes`, `max_stocks_per_topic` | |

注意 `date` 格式各端点可能差异，部分接 `YYYY-MM-DD`、部分接 `YYYYMMDD`——首次调用先看返回是否为空，再核实。

### K 线、情绪、人气

| 端点 | 参数 | 备注 |
|---|---|---|
| `/kline/top` | `by`, `limit`, `min_consecutive`, `min_red_days`, `date` | |
| `/kline/stock/{code}` | `code`（path 参数） | 裸码 |
| `/sentiment/analysis` | （无） | 五因子情绪 |
| `/sources/{source_id}/list` | `source_id`, `date`, `start`, `end`, `pool_name` | 通用源池 |

## 常见踩坑

1. **`/realtime/quotes` 用 `codes=` 取不到个股**  
   2026-06-16 之前：参数名只接 `symbols`，传 `codes` 会触发"无 symbols → 回默认大盘指数组合"分支，看似返回 7 个指数其实是 fallback。  
   之后：`codes` 也接（向后兼容别名）。
2. **`commodity-dossier` 用 `subject=gold` 返回空**  
   正确参数是 `type=gold`。
3. **`fund-dossier` 用 `ts_code=001302.OF` 返回空**  
   推荐用 `code=001302`（纯裸码）。如果就是要用 ts_code，也支持，但要确认数据源有该基金。
4. **`strategies/yp-topic` 路径不存在**  
   优品题材的查询路径是通过 `/sources/yp_topic/...` 或直接走 fin-data MySQL，**不是 `/strategies/yp-topic`**。

## 如何最快验证某端点参数

```bash
# 1. 看 openapi（最权威）
curl -s http://localhost:8000/openapi.json | jq '.paths["/api/v1/realtime/quotes"].get.parameters'

# 2. 看 SKILL.md（一线干活规范）
cat /root/workspace/skills/fin-data-realtime-quotes/SKILL.md

# 3. 看路由源码（终极真相）
grep -rn "/realtime/quotes" /root/workspace/ai-agent-platform/services/fin_data/*.py
```

---

## fin-data skill 选型速查（2026-06-16 增强）

> 写这一节是因为 skill list 注入版每条压到 35-50 字符后，**"何时使用 / 数据源分类 / 防错红线"** 都不再呈现给 LLM。这一节作为"二跳"参考——LLM 在不确定选什么 skill 时来这里查。

### 入口型 vs 原子型（弄清这个再选）

⭐ **入口型 skill（综述 / 多端点聚合 / 信号雷达）**——先来这里，省 5-10 次原子调用：
- `fin-data-dossier` — "看看 X" / "X 怎么样" / "X 基本面" / 综述类问法。9 端点：个股 / 大盘 / 行业 / 商品 / 港股 / 美股 / 基金 / 单股信号 / 大盘策略
- `fin-data-strategy-signals` — "X 有什么信号" / "今天有什么机会" / "多源共振"。哲学：fin-data 给事实矩阵 → LLM 综合
- `fin-data-aspd-index` — A 股直连导引（非 Tushare）。问研报 / 资金流 / F10 / 五档 / 一致预期先来这
- `fin-data-index` — 泛化"市场怎么样"导引（不直接查库）
- `fin-data-query` — A 股本地库兼容入口（导引）

🧱 **原子型**——明确知道要哪一类数据时用，按"数据维度 → skill" 速查：

| 你想要的数据 | 用哪个 |
|---|---|
| 实时报价（A股/港股/指数） | `fin-data-realtime-quotes` |
| 实时五档盘口 | `fin-data-aspd-quote-realtime`（通达信） |
| 实时贵金属 | `fin-data-precious-metals` 或 `gold` |
| 日线 / K 线 | `fin-data-stock-quote` (A) / `fin-data-hk-quote` (HK) / `fin-data-us-quote` (US) / `fin-data-etf-quote` (ETF) |
| PE / PB / 市值 | `fin-data-stock-daily-basic` |
| ROE / 财务指标 | `fin-data-fina-indicator` (A) / `fin-data-hk-fina` (HK) / `fin-data-us-fina` (US) |
| 三大报表 | `fin-data-fina-statement` (A) / `fin-data-hk-fina` (HK) / `fin-data-us-fina` (US) |
| 一致预期 EPS（A） | `fin-data-aspd-eps-forecast` ← Tushare 没有 |
| 一致预期 EPS（港 / 美） | `fin-data-stock-web-quote`（yfinance） |
| 分钟级主力资金 | `fin-data-aspd-moneyflow` ← Tushare 只有日级 |
| 研报列表 + PDF | `fin-data-aspd-research` → `fin-data-aspd-research-pdf` |
| 巨潮公告（按个股）| `fin-data-aspd-announcements` ← Tushare `anns_d` 按日期批量 |
| F10 文本 9 大类 | `fin-data-aspd-f10` ← Tushare 没有 |
| 涨停 / 炸板 / 连板 | `fin-data-stock-limit` 或 `fin-data-pool`（本地落库） |
| 题材 / 板块逻辑 | `fin-data-topic` |
| 沪深港通 | `fin-data-flow-hsgt`（含 CCASS） |
| 沪深港通南向 | `fin-data-hk-ggt` |
| 龙虎榜 / 大宗交易 | `fin-data-flow-trade` 或 `fin-data-org-trade`（本地落库） |
| 行业指数 | `fin-data-index-sector`（4 家：申万 / 中信 / 东财 / 同花顺） |
| 行业成分 | `fin-data-index-component` |
| 国债 / TIPS / 利率曲线 | `fin-data-rate-bond` |
| 货币市场利率 / LPR / Shibor | `fin-data-rate-money` |
| 黄金宏观 5 层论据 | `fin-data-composite-gold-context` |
| 沪伦金价差 | `fin-data-composite-gold-spread` |
| GDP / PMI / 社融 | `fin-data-macro` |
| 公募基金净值 / 持仓 | `fin-data-fund-nav` / `fin-data-fund-portfolio` |

### 数据源分类（用来判定故障类型）

| 标记 | 含义 | 故障时 |
|---|---|---|
| **[Tushare]** | 走 Tushare HTTP（`/api/v1/tushare/*`） | 上游 token 限流时退避，1 小时后再试 |
| **[ASPD 直连]** | A 股直连数据源（东财 / 通达信 / 同花顺 / 巨潮，非 Tushare） | 上游变 → 503，不是 fin-data bug |
| **[本地落库]** | crawl 后入 MySQL（`/api/v1/strategies/*`, `pool`, `topic`, `flash`, `popular`, `emo-mover`, `org-trade`, `kline`, `industry-leaders`） | 看 crawl 进程是否还在跑 |
| **[Yahoo yfinance]** | `fin-data-stock-web-quote` | 偶尔限频 |
| **[Finnhub]** | `fin-data-finnhub` / `ash-us-daily-momentum-report` | 需 `FINNHUB_API_KEY` |
| **[妙想]** | `mx_*` 系列（fallback 角色） | 综述优先 `fin-data-dossier`，妙想兜底 |
| **[天天]** | `ttfund-*` 系列 | 需 `TTFUND_APIKEY` |

### 易混淆 skill 区分

| 看起来像 但其实不是 | 真相 |
|---|---|
| `fin-data-realtime-quotes` vs `fin-data-aspd-quote-realtime` | 前者腾讯 1 档；后者通达信 **五档** + servertime |
| `fin-data-stock-limit` vs `fin-data-pool` | 前者 Tushare 当日涨跌停族；后者本地落库选股通全池子（含强势 / 次新 / 跌停等） |
| `fin-data-flow-trade` vs `fin-data-org-trade` | 前者 Tushare 实时；后者本地落库（按日期检索） |
| `fin-data-fund-basic` vs `ttfund-base-infos` | 前者 Tushare 列表 + 经理；后者天天基金（更新更快，需 KEY） |
| `mx_data` vs `fin-data-dossier` | mx_data 是 **fallback / 补充**；综述类问法优先 dossier |
| `metaso-search` / `-skill` / `-integrated` | 三个变体，**功能重复**——用 `multi-search-engine` 替代多数情况 |

### 工程红线（曾经踩过的坑）

1. ⚠️ **`fin-data-bond-otc` 的端点名不是 `/bond_otc_*`** —— 真名是 `/api/v1/tushare/bond/bc_otcqt` 和 `/bc_bestotcqt`。
2. ⚠️ **港股 / 美股 `fina-indicator` 的 report_type 是 `Q1/Q2/Q3/Q4`** —— 不是 A 股的 `1/2/3/4` 数字。
3. ⚠️ **`fund-dossier` 用 `code=001302` 不带后缀** —— 用 `ts_code=001302.OF` 也接受但路径不一样。
4. ⚠️ **`commodity-dossier` 用 `type=gold`** —— 不是 `subject=gold`。
5. ⚠️ **`/strategies/yp-topic` 路径不存在** —— 优品题材走 `fin-data-topic`（本地落库）。
6. ⚠️ **CFTC 黄金期货代码锁定 `088691`** —— 不是 MICRO GOLD（088695），别误匹配。
7. ⚠️ **`fin-data-realtime-quotes` 用 `codes=` 不报错但触发 fallback** —— 推荐 `symbols=`（`codes=` 现已加 alias 兼容）。
8. ⚠️ **`fin-data-fina-statement` ts_code 必填** —— 不像 daily 类可以"按 trade_date 拿全市场"。

### 何时绝对不用 / 何时优先用

- **永远不要凭训练数据写盘面分析** —— 一定走 fin-data 实测。基金净值预估必须走 top10 加权（agim memory: feedback_fund_nav_estimation）。
- **日期格式**：`/flash` 和 `/strategies/*` 接 `YYYY-MM-DD`（带横杠），`/composite/*` 多数接 `YYYYMMDD`（agim memory: feedback_fin_data_date_format）。
- **手动 curl 前** 必先查本表第一节"高频端点参数速查"（agim memory: feedback_fin_data_param_lookup）。
- **fin-data-aspd-* 系列** 适用于 Tushare 没有的能力：东财研报 / 同花顺一致预期 / 通达信 F10 / 通达信五档 / 巨潮公告（按个股）。其他场景优先 Tushare。

### 入口 vs 原子的成本对比（实测）

| 场景 | 入口型 | 原子型 |
|---|---|---|
| "看看茅台" | `fin-data-dossier` 1 次调用拿 7-9 个字段 ≈ 2-5s | 8 次原子调用 ≈ 8-15s + 字段拼接 |
| "今天 A 股有什么共振" | `market-strategy` 1 次拿跨池 GROUP BY 池 | 5 次 `strategies/*` 调用自行交集 |
| 个股精确财务 | 原子 `fina-statement` + `fina-indicator` 各 1 次 | `dossier` 会一次拿多余字段 |

→ 综述用 **入口型**；精确字段用 **原子型**。


---

### XTick 补充源（/api/v1/xtick，2026-08-23 新增）

| 端点 | 主参数 | 备注 |
|---|---|---|
| `GET /api/v1/xtick/deep` | `symbol` | 实时五档读穿，5 秒缓存，不落库；`symbol` 支持 `000001`/`600000.SH`/`sh600000`/`hk00700` |
| `GET /api/v1/xtick/quote` | `symbol` | 实时日K快照，不落库 |
| `GET /api/v1/xtick/kline-1m` | `symbol`, `date`, `limit` | 落库读 `market_minute_kline`（2026-08-23 起增量） |
| `GET /api/v1/xtick/amount` | `date`（可选） | 落库读 `market_amount_stat`，缺省取最新一天 |
| `GET /api/v1/xtick/fundamental` | `symbol`, `limit` | 股东户数/十大股东/十大流通股东/股本 |
| `GET /api/v1/xtick/minute-rt` | `symbol`, `fq` | 实时分钟K，5 秒缓存，不落库 |
| `GET /api/v1/xtick/kline-market` | `symbol`, `period`, `fq`, `start_date`, `end_date` | 多周期K读穿，历史窗口 ≤31 天 |
| `GET /api/v1/xtick/history` | `symbol`, `trade_date` | 五档历史按日读穿，单股/日可达数千条，勿批量落库 |
| `GET /api/v1/xtick/indicator` | `symbol`, `name`, 透传 `fq`/`period`/`startDate`/`endDate`/`inReal`/`scale`/`round`/`optIn*` | 50+ 技术指标（服务端计算） |

---

### 中国经济资金流动全景图（/api/v1/composite/macro-economy-flow，2026-08-25 完善）

| 端点 | 主参数 | 说明 |
|---|---|---|
| `GET /api/v1/composite/macro-economy-flow` | `year`（可选） | 全景图全量数据（nodes/edges/directives/reports），缺省取最新切片；响应含 `availableYears`；30min 缓存 |
| `GET /api/v1/composite/macro-economy-flow/manual` | `year`（可选） | 人工维护清单：nodes 含 stats 的 `auto/manual/key` 标记 + 每节点 `overridden{tagline,role}` + `manualOverrides`；无切片时 `success:false` + 中文错误 |
| `GET /api/v1/composite/macro-economy-flow/compare` | `from_year`, `to_year` | 跨年对比（flowDiffs + statDiffs），需 ≥2 个切片 |
| `POST /api/v1/composite/macro-economy-flow/manual` | body `{year, updates:[...]}` | 写人工覆盖层（`data/economy_flow/manual_overrides_<year>.json`），原子写 + 文件锁；支持修正 `{node,label,value}`、录入（label 不存在时新增）、叙事 `{node, field:'tagline'\|'role', value}`、回滚 `{op:'revert', node, label}` |

**覆盖层规则（铁律）**：
1. 修正/录入**不直接改切片 JSON**，写入 `manual_overrides_<year>.json`，读取时叠加——可回滚、可审计。
2. **自动化字段（stats 带 `key`）不可人工覆盖**：POST 拒绝（「自动化字段不可人工覆盖」），前端只读。
3. label ≤80 字、value ≤500 字；`updates` 每项必须是对象；空列表报错。
4. 删除覆盖层文件即还原切片原值；`op:revert` 删除单条覆盖。
5. 写入用 `mkstemp` + `fsync` + `os.replace`（原子），POST/revert 加 `fcntl.flock` 防并发丢更新。

**前端**：dashboard（0.0.0.0:8001）→ fin-data → 宏观 →「全景·人工维护」（`#economy-flow-manual` 深链直达）；配色跟随 dark/light 主题（CSS 变量，勿硬编码颜色）。
