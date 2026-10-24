# 数据取数 Playbook — 按资产类型 / 时间口径速查

> portfolio-tracker 内所有取数逻辑的真源参考。
> 新增持仓品种时**先查此文档**，按对应小节复用现成函数，不要从头分析数据源。
>
> 最后更新：2026-06-09

---

## 一、原则速记（4 条）

1. **指数类基金** → 用对应指数实时即可，**忽略 top10**
2. **A 股主动/主题型基金** → top10 实际涨幅（T 日实时）+ 板块代理（剩余仓位）
3. **QDII 基金** → top10 按市场分流：美股 T-1 daily / A 股 / 港股 T 日实时
4. **个股报告** → 所有股价用最新实时，能拿 T 日就不用 T-1

---

## 二、按资产类型取数 SOP

### 2.1 A 股个股
**通用接口**：`/api/v1/realtime/quotes?symbols=sz000426`（腾讯 qt.gtimg.cn 转发）

| 项 | 说明 |
|---|---|
| 接口示例 | `GET /api/v1/realtime/quotes?symbols=sz000426,sh600519` |
| 代码格式 | `sz` + 6 位（深市）/ `sh` + 6 位（沪市）/ `bj` 不支持 |
| 返回字段 | `close, change_percent, amount, timestamp` |
| 时间口径 | **T 日实时**（盘中分钟级，盘后收盘价） |
| 稳定性 | 高（腾讯转发） |
| common.py 函数 | `a_realtime_quote(symbol)` 接受 `000426.SZ` 或 `sz000426` |
| 退避链 | realtime/quotes → tushare daily（T-1）→ 标记不可用 |

**已知坑**：
- 北交所（4/8 开头）部分不支持
- 盘前（9:30 前）返回的是昨日收盘
- ST 股代码可能加前缀需要处理

### 2.2 港股个股
**通用接口**：`/api/v1/realtime/quotes?symbols=hk00700`

| 项 | 说明 |
|---|---|
| 接口示例 | `GET /api/v1/realtime/quotes?symbols=hk00700` |
| 代码格式 | `hk` + 5 位（如 `hk00700`） |
| 返回字段 | `close, change_percent, amount, timestamp` |
| 时间口径 | **T 日实时** |
| 稳定性 | 高 |
| common.py 函数 | `hk_realtime_quote(ts_code)` 接受 `00700.HK` 或 `hk00700` |
| 退避链 | realtime/quotes → `tushare/hk/quote/realtime`（503 限频）→ dossier quote_5d daily（T-1）|

**已知坑**：
- `tushare/hk/quote/realtime` 限频 2 次/小时，**不要做首选**
- `realtime/quotes?symbols=00700.HK` 格式**不支持**，必须用 `hk00700`
- 小盘港股 dossier 的 quote 字段经常 503（不影响 quote_5d）

### 2.3 美股个股
**通用接口**：`/api/v1/findata/us/quote/daily?ts_code=NVDA`

| 项 | 说明 |
|---|---|
| 接口示例 | `GET /api/v1/findata/us/quote/daily?ts_code=NVDA&start_date=20260601&end_date=20260609` |
| 代码格式 | **裸 ts_code，不要带 .O/.N 后缀**（如 `NVDA`, `QQQ`, `AAPL`） |
| 返回字段 | `close, pct_chg, vol, trade_date` |
| 时间口径 | **T-1 美股交易日**（北京时间 6/9 跑到的最新是 6/8 周一收盘） |
| 稳定性 | 高 |
| common.py 函数 | `_etf_us_daily_pct_today()` 通用，可参考 |
| QDII 对接逻辑 | 中国 QDII 公布"日期 X 净值" ≈ X 当天北京时间凌晨美股收盘 ≈ X-1 美股交易日 |

**已知坑**：
- 周一/周二上午跑：最新还是上周五（周末美股不交易）
- IXIC（指数）daily 接口 T+1~T+2 lag，**用 QQQ 个股 daily 替代更准**
- 不支持 OTC 股票（粉单）

### 2.4 港股 ETF / QDII-ETF（A 股上市的）
**通用接口**：跟 A 股个股一样
| 接口示例 | `GET /api/v1/realtime/quotes?symbols=sh159632,sh513100` |

常用代码备查：
- `sh510500` 中证500 ETF
- `sh510300` 沪深300 ETF
- `sh518880` 黄金 ETF（华安）
- `sh512400` 申万有色 ETF
- `sz159632` 纳斯达克 ETF（华安）
- `sh513100` 纳指 ETF（国泰）
- `sh513500` 标普500 ETF
- `sz159834` 黄金 ETF（注意：不是纳指）

### 2.5 指数（中证500/沪深300/中证 A500/恒指）
**A 股指数实时**：`/api/v1/realtime/quotes?symbols=sh000905`（中证500 索引代码 000905）
**A 股指数 daily**：`/api/v1/findata/index_daily?ts_code=000905.SH`

常用：
- `sh000001` 上证 / `sh000016` 上证50 / `sh000300` 沪深300 / `sh000905` 中证500 / `sh000510` 中证 A500
- `sz399001` 深证成指 / `sz399006` 创业板指
- `hk hsi` 恒生指数（接口需测试）

### 2.6 申万行业指数
**接口**：`/api/v1/findata/index/sector/sw?ts_code=801080.SI&start_date=...&end_date=...`

| 项 | 说明 |
|---|---|
| 时间口径 | **T+1 lag**（当日数据要次日才入库） |
| 代码格式 | `801XXX.SI`（申万一级） |
| 实时接口 | **不可用**（rt_idx_k 限频 1 次/天） |
| 替代方案 | 用对应申万 ETF 实时（精度类似） |

常用申万一级：
- `801080.SI` 电子（→ 替代 ETF: 512760 半导体）
- `801890.SI` 机械设备
- `801050.SI` 有色金属（→ 替代 ETF: 512400）
- `801150.SI` 医药生物（→ 替代 ETF: 512170）
- `801120.SI` 食品饮料

### 2.7 公募基金（开放式）
**核心 dossier**：`/api/v1/composite/fund-dossier?code=014156&preset=basic`

返回结构：
- `nav_5d.latest_nav` / `latest_date`（最新公布净值，T-1 披露）
- `portfolio.items[]`（top10 重仓，`symbol` + `stk_mkv_ratio`）— A 股基金有，QDII 缺失
- `manager.active[].name`（基金经理）

**估算今日净值**：用 `common.py` 的 `estimate_fund_nav_today(code)`，按品种自动走对应规则。

### 2.8 QDII 基金（特殊）
QDII 持仓 fin-data Tushare **不覆盖**。

**top10 数据源退避链**：
1. **妙想 mx_data**（10 次/天配额）
2. **holdings.yaml `top10_static`**（季度披露后手动更新）
3. 都失败 → 纯 sector_proxy（QQQ daily 兜底）

**净值算法**：
- 用 X-1 美股交易日（如 6/8 周一）的个股 daily 加权 top10
- 持仓里的 A 股部分用 T 日实时
- 持仓里的港股部分用 T 日实时
- 剩余仓位用 QQQ daily 代理

### 2.9 黄金 / 白银 / 贵金属
**实时接口**：`/api/v1/realtime/precious-metals`

返回：
- `hf_XAU` 伦敦金现货
- `hf_XAG` 伦敦银现货
- `hf_XPT` 铂金
- `hf_XPD` 钯金

**上金所合约**：`/api/v1/findata/sge_daily?ts_code=Au99.99`

**口径**：
- 实物金 / 黄金 ETF / 积存金 → 都跟伦敦金 hf_XAU 走，β ≈ 1
- 主题黄金股基金（001302）→ top10 是黄金股，**不能直接用伦敦金代理剩余**，否则会偏差大（实测 6/9 偏差 7%+）

### 2.10 商品（原油、铜等）
- 原油：fin-data 有 hf_CL（WTI 实时）
- 铜：fin-data 有 hf_HG / 上期所 cu1810 等
- 暂未在 portfolio-tracker 上线，新增时按 hf_* 接口扩展

---

## 三、时间口径决策表

| 数据需求 | 第一选择 | 备选 | 兜底 |
|---|---|---|---|
| A 股个股 T 日 | realtime/quotes | tushare daily T-1 | 标"不可用" |
| 港股个股 T 日 | realtime/quotes hkXXXXX | hk/quote/realtime | dossier quote_5d |
| 美股个股 T-1 | us/quote/daily | — | etf realtime（A 股映射）|
| A 股指数 T 日 | realtime/quotes shXXXXXX | tushare index_daily T-1 | — |
| 申万行业 T 日 | 对应 ETF realtime | sw_daily T-1 | mx_data realtime |
| 黄金价格 | realtime/precious-metals | sge_daily | 黄金 ETF realtime |
| QDII 净值估算 | 自定义算法（按品种）| — | — |

---

## 四、新增持仓品种检查清单

收到新持仓时按这 5 步：

### Step 1：分类
是个股 / 指数基金 / 主动基金 / QDII / 商品 / 其他？

### Step 2：找接口
查上面的"按资产类型 SOP"，确认接口可用 + 测试一次 curl。

### Step 3：定义时间口径
- T 日实时？T-1 daily？X-1 美股交易日？

### Step 4：写退避链
至少 3 层：首选 → 备用 → 兜底（标记不可用）

### Step 5：加到 holdings.yaml + 改 common.py
- holdings.yaml 加 `proxy_chain` / `top10_static`（QDII）等
- common.py 如果新数据源类型，加新 helper 函数
- 跑一次 closing_brief 验证

---

## 五、Anti-pattern（避坑速记）

❌ **港股个股**不要默认走 `tushare/hk/quote/realtime`（限频）→ 走 `realtime/quotes?symbols=hk00700`
❌ **美股个股**不要带 `.O`/`.N` 后缀 → 用裸代码 `NVDA`
❌ **A 股纳指 ETF**（如 159632）不要用作 QDII 当日代理 → 那是期货预期，QDII 锁定 T-1 美股
❌ **申万 sw_daily** 不要期待 T 日数据 → T+1 lag，盘后立即跑会用昨日数据
❌ **主题基金（001302）**剩余仓位不要用单一商品代理外推 → 用 top10 + 板块加权
❌ **QDII top10 用 dossier**：fund-dossier 拿不到 → 走 mx_data 或 hard-code
❌ **基金净值估算**不能用昨日 NAV × 主题词单一指标 → 必走 top10 加权

---

## 六、配额 / 限频清单

| 接口 | 限制 | 应对 |
|---|---|---|
| `tushare/hk/quote/realtime` | 2 次/小时 | 不要做首选 |
| `tushare/index/quote/realtime` (rt_idx_k) | 1 次/天 | 不可用 |
| `mx_data` | 10 次/天 | 优先 weekly_review 用，节约用 |
| `realtime/quotes`（腾讯） | 几乎无限 | 主力使用 |
| `realtime/precious-metals` | 无限 | 主力使用 |
| `us/quote/daily` | 无限 | 主力使用 |
| Anthropic Claude API | OAuth 配额 | 月度内充足 |

---

## 七、常见接口端点全集（速查）

```
# 个股 / 实时
GET /api/v1/realtime/quotes?symbols=...        # 多 A 股 / 港股 / ETF 实时
GET /api/v1/realtime/precious-metals           # 贵金属实时

# 港股
GET /api/v1/composite/hk-stock-dossier?code=XXXXX&preset=basic
GET /api/v1/findata/hk/fina/indicator?ts_code=XXXXX.HK
GET /api/v1/findata/hk/quote/daily?ts_code=XXXXX.HK&start_date=...
GET /api/v1/findata/hk/quote/realtime?ts_code=XXXXX.HK    # 限频，避用

# A 股
GET /api/v1/composite/stock-dossier?code=XXXXXX&preset=full
GET /api/v1/findata/daily_basic?ts_code=XXXXXX.SH&trade_date=YYYYMMDD  # PE/PB
GET /api/v1/findata/index_daily?ts_code=000905.SH&start_date=...

# 美股
GET /api/v1/findata/us/quote/daily?ts_code=NVDA&start_date=...
GET /api/v1/findata/index/quote/global?ts_code=IXIC&start_date=...

# 基金
GET /api/v1/composite/fund-dossier?code=XXXXXX&preset=basic
GET /api/v1/findata/fund/portfolio?ts_code=XXXXXX.OF&period=YYYYMMDD  # QDII 不覆盖
GET /api/v1/findata/fund/nav?ts_code=XXXXXX.OF

# 行业 / 板块
GET /api/v1/findata/index/sector/sw?ts_code=801XXX.SI&start_date=...

# 贵金属
GET /api/v1/findata/sge_daily?ts_code=Au99.99&start_date=...

# 大盘 / 市场
GET /api/v1/composite/market-dossier?preset=basic
GET /api/v1/findata/trade_cal?start_date=YYYYMMDD  # 交易日判断

# 妙想（节省配额）
POST mx_data via /root/.claude/skills/mx_data/script.py
```

---

## 八、维护日志

| 日期 | 改动 |
|---|---|
| 2026-06-09 | 首版。基于 portfolio-tracker 4 条规则迭代后的全口径取数 SOP |

