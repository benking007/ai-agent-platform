---
name: fin-data-fundamental-review
description: 中长期价值投资基本面审视。6 操作：thesis-tracker / earnings-review / valuation-review / sector-deep-dive / commodity-thesis-tracker / fund-thesis-tracker。当用户问「持仓 X 还能拿吗」「X 财报怎么样」「X 估值审一审」「X 行业立论」「我的论点是否还成立」「持仓复盘」「黄金/基金还能拿吗」「风格漂移」时使用。本地 fin-data 优先，严禁 WebSearch 作基本面来源；三色 flagging。
---

# fin-data-fundamental-review（价值投资基本面审视）

> **退役说明（2026-09-09）**：研究编排（`4c5e7fd` / `cd4acb2` / `cfe4723`）与 screen 模板（`de3e2a1`）已退役。本 skill 按单片手动调用使用；不得自称会自动编排。

**API 根地址**：默认 `http://localhost:8000`，可通过环境变量 `FIN_DATA_BASE_URL` 配置。方法论细节（Anthropic 四 skill 改写、数据优先级、三色阈值）见正文，勿依赖 description 截断后的半句。

## 何时使用 / 路由表

| 用户问法 | 调用操作 | 边界 |
|---|---|---|
| 「我持有的 X 现在还能拿吗」「我的论点还成立吗」「X 持仓复盘」 | **thesis-tracker** | 必须有论点档案；没有就先建 |
| 「X 季报怎么样」「X 业绩点评」「X 年报出了帮我看看」 | **earnings-review** | 仅财报披露后 24-48h 内调用最有价值 |
| 「X 现在贵吗」「X 估值高不高」「X 合理价格区间是多少」 | **valuation-review** | 含 DCF 关键参数清单 + 可比公司 + 历史估值分位数 |
| 「Y 行业怎么样」「Y 板块值得布局吗」「半导体行业立论」 | **sector-deep-dive** | 行业边界要先定，否则范围发散 |
| 「我的黄金还能拿吗」「白银周期到顶了吗」「商品论点是否成立」 | **commodity-thesis-tracker** | 仅适用于贵金属/原油/工业金属等无现金流标的 |
| 「我那只基金还能拿吗」「基金风格有没有漂」「基金重仓里有什么」 | **fund-thesis-tracker** | 公募基金 / ETF，穿透到 top10 重仓股 |

**不属于本 skill 的场景**：
- 「看看 X」/ 「X 综述」/ 「X 怎么样」（笼统问法）→ 走 [fin-data-dossier](../fin-data-dossier/SKILL.md)
- 「X 今天涨跌」/ 「X 多源命中信号」/ 短期动量 → 走 dossier 的 stock-signals 或 fin-data-strategies
- 「X 当日五档买卖」/ 资金流盘中 → 走 fin-data-aspd-quote-realtime / fin-data-aspd-moneyflow

---

## §1 数据优先级铁律（横切，**违反算 tool-routing 错误**）

1. **第 1 优先 — 本地 fin-data API**：dossier 系列、fina-statement、fina-indicator、aspd 系列、cz-strategy、industry-leaders、hk-fina、us-fina。每个数字必须能映射回某个 `/api/v1/...` 端点
2. **第 2 优先 — 付费数据栈**：Tushare 直查（fin-data 未封装的字段）。妙想（`mx_data` / `mx_search`）若环境提供妙想 MCP 且工具存在则可用（关系图谱 / 高管经历），否则略过；不得当成必然可用。美股实时走 `fin-data-us-quote` / `fin-data-us-fina` / dossier `us-stock-dossier`，勿路由 Finnhub（通道未配置）
3. **❌ 严禁** 把 WebSearch / WebFetch 的结果作为**基本面数字**来源。WebSearch 仅允许用于：
   - 事件背景检索（"X 公司最近爆什么雷"）
   - 行业新闻定性（"国常会出什么政策了"）
   - **任何 WebSearch 拿到的数字，必须在 fin-data 二次核对，不能直接进结论**

每段分析必须在末尾列 `_sources`：
```
_sources:
- fin-data/api/v1/composite/hk-stock-dossier (fundamentals/quote_5d)
- fin-data/api/v1/aspd/research?ts_code=...&days=30
```

---

## §2 三色 Flagging 规则（横切）

| 颜色 | 偏差 | 含义 | 建议动作 |
|---|---|---|---|
| 🟢 | ≤ 5% vs 共识/上期/论点假设 | 维持 | 不动 |
| 🟡 | 5-15% 偏差 / 趋势减速 / 估值 ±1σ | 关注 | 下次复盘加权 |
| 🔴 | >15% 偏差 / 论点破坏 / 财务契约触发 / 估值 ±2σ | 提示动作 | 减仓 / 出清 / 重审 |

**估值场景的 ±σ 计算**：取该股自身过去 5 年 PE-TTM 分布的均值 ± 标准差，不用行业中位数（防止行业本身被歪曲）。

---

## §3 操作 1：thesis-tracker（投资逻辑跟踪，**最核心**）

### 输入
- 标的代码（必须）
- 投资论点档案（必须，从 agim memo 读；缺则强制问用户写一份）

### 4 步法（搬自 Anthropic portfolio-monitoring）

**Step 1 — Financial Package**
- A 股：`/composite/stock-dossier?code=<6位>&preset=fundamentals`
- 港股：`/composite/hk-stock-dossier?code=<5位>&preset=basic`
- 美股：`/composite/us-stock-dossier?symbol=<TICKER>&preset=basic`
- 关键 12 字段：营收、净利、毛利率、ROE、经营现金流、自由现金流、有息负债、净资产、EPS、PE-TTM、PB、市值

**Step 2 — KPI 偏差分析**
- 算 YoY / QoQ / vs 共识（fin-data-aspd-eps-forecast）
- vs 论点假设（论点档案里写的"预期营收增速 ≥X%"等）
- 标 🟢🟡🔴

**Step 3 — 论点回检**
对论点档案里每一条假设，逐条判断：
- ✅ 仍成立（数据支持）
- ⚠️ 动摇（数据偏离但未破坏）
- ❌ 破坏（关键假设被证伪）

**Step 4 — Trend 叠图**（产出文字，不画图）
- 4-8 期主要 KPI 走势：写"营收 4Q 同比 +9.1% / +8.5% / +7.2% / +6.8%"这种递减趋势文字版
- 趋势减速 → 🟡

### 论点档案 schema（用 agim memo 存）
```yaml
what: "重庆机电投资论点"
who: user
where_label: "02722.HK"
why: |
  1. 重庆国资改革预期（核心论点）
  2. 输配电板块 + 风电主轴受益新能源
  3. PB <1，深度价值
失败条件:
  - 国资改革停滞 >1 年
  - PB 跌破 0.6
  - 主营毛利率连续 2 期 <X%
预期 KPI:
  - 年报营收增速 ≥ 5%
  - 净资产收益率 ≥ 6%
```

### 输出
- 1 段结论：当前持仓评价（继续持有 / 减仓 / 出清）
- 论点回检 3-5 条（每条带 ✅⚠️❌）
- KPI 偏差表（带三色 flag）
- 4-8 期 KPI 走势文字
- 触发 🔴 时**强制建议**用户决定是否动作

---

## §4 操作 2：earnings-review（财报点评）

### 触发
- 用户手工触发（"X 财报出了帮我看看"）
- 财报披露日（用 `fin-data-aspd-announcements` 监控）

### 数据拉取
1. 三大表：`fin-data-fina-statement?ts_code=...&period=最新`
2. 财务指标：`fin-data-fina-indicator?ts_code=...`
3. 共识 EPS：`fin-data-aspd-eps-forecast?code=...`（差比共识）
4. 最近研报：`fin-data-aspd-research?code=...&days=14`（看卖方点评口径）

### 产出结构（~1500 字，机构版的 1/3）

**一句话结论**：beat / in-line / miss（vs 共识 EPS / 营收）

**关键变化 5 条**（每条带 ±% 和三色 flag）：
- 营收：YoY ±X% [vs 共识 ±Y%] 🟢/🟡/🔴
- 净利：YoY ±X% 🟢/🟡/🔴
- 毛利率：±X pp（百分点）🟢/🟡/🔴
- 经营现金流：±X% 🟢/🟡/🔴
- 一条该公司特异的关键指标（互联网股看 DAU、银行看净息差、银锡看金属产量）

**现金流质量预警**
- 净利 vs 经营现金流偏差 ≥ 30% → 🟡 提示"利润质量需关注"
- 应收账款增速 > 营收增速 2x → 🟡

**关键 12 字段表**（精简版三大表）

**业绩点评 ~200 字**：把上述数据串成投资视角的解读，不堆数

### 不做
- ❌ 8-12 页机构报告
- ❌ 8-12 张图
- ❌ 模板化的"展望未来"套话

---

## §5 操作 3：valuation-review（估值审核 + 可比公司 + IC-memo）

### 三段结构

**Part A — DCF 关键参数清单**（**不算 DCF，只列关键参数**）
- WACC（无风险利率 + 风险溢价 + β）
- 长期增长率 g（不应高于该国 GDP 增速）
- FCF margin（自由现金流率）
- 资本开支强度（Capex / 营收）
- 终值倍数（EV/EBITDA 永续法 or Gordon）
- 列出后**让用户填**——LLM 不擅长拍 DCF，给参数清单让人决策更可信

**Part B — 可比公司分析**（搬自 Anthropic comps-analysis）
- 选 5-10 家**truly comparable**（同业、同体量量级、同周期阶段）
- 数据源：
  - A 股：`fin-data-stock-daily-basic` 拿 PE/PB；`fin-data-fina-indicator` 拿 ROE/毛利率
  - 港股：`fin-data-hk-fina/indicator`
  - 美股：`fin-data-us-fina/indicator`
- 两段表：
  - 经营指标：营收、营收增速、毛利率、净利率、ROE
  - 估值倍数：市值、EV、EV/Revenue、EV/EBITDA、PE、PB
- 每段统计：Max / 75% / 中位数 / 25% / Min（搬自 comps-analysis）

**Part C — 历史估值分位数**
- 当前 PE-TTM 在该股**自身过去 5 年**分布的什么分位
- 当前 PB 同样算分位
- 分位 < 30% → 🟢（便宜区）/ 30-70% → 中性 / >70% → 🟡（偏贵）

### IC-memo 模式（高阶产出，可选）
用户问"完整的投资备忘录" → 在 valuation-review 后追加：
- **投资逻辑**（3-5 条）
- **估值锚**（合理价区间）
- **上行情景**（base / bull）
- **下行情景**（bear，关键风险触发后跌到哪）
- **关键风险**（3 条）
- **退出条件**（何时减仓 / 出清）
- **仓位建议**（基于风险收益比）

---

## §6 操作 4：sector-deep-dive（行业研究）

### 6 步（搬自 Anthropic sector-overview，缩减）

**Step 1 — Scope**
- 行业边界（申万一级 / 二级，用 `fin-data-index-basic`）
- 你为什么关心这个行业（用户写 1 句）
- 时间窗（短期催化 / 长期格局）

**Step 2 — 市场综述**
- `fin-data-dossier/industry-dossier?keyword=<名>` 拿 overview / trend_5d / topics
- 行业 PE/PB、流通市值、最近 5 日趋势

**Step 3 — 龙头 5-10**
- `fin-data-industry-leaders` 池里按 name 模糊匹配 top 10
- 每家：营收、净利、毛利率、ROE（用 fina-indicator 批量拉）

**Step 4 — 估值上下文**
- 行业 PE/PB 历史分位（用 `fin-data-stock-daily-basic` 的指数版）
- 横向：本行业 vs 沪深300 / 中证500 / 行业平均
- 三色 flag

**Step 5 — 催化剂 / 风险**
- `fin-data-flash`（同花快讯）+ `fin-data-topic`（优品题材）按关键词搜
- 政策面：`fin-data-aspd-news-global`
- 列 3 个正向催化 + 3 个负向风险

**Step 6 — 投资含义**
- 是否值得进一步深读个股？哪几家？
- ⚠️ **必标日期**——行业分析易过期

---

## §7 操作 5：commodity-thesis-tracker（贵金属 / 商品论点跟踪）

### 适用范围
- 黄金 / 白银 / 铂金 / 钯金（贵金属）
- 原油 / 铜 / 铝（工业大宗，未来扩展）
- ❌ **不适用于股票**——股票走 thesis-tracker

### 为什么不能复用 thesis-tracker
商品无财报、无现金流、无可比公司。其价值由 **宏观 + 供需 + 价格** 三层因子驱动，需独立框架。

### 三层 KPI 框架

**层 1 — 宏观锚（决定方向）**
- **美国实际利率**（10Y TIPS）：黄金的核心反向锚
  - 数据源：`fin-data-rate-bond`
  - 阈值：< 1% 偏多 🟢 / 1-2% 中性 🟡 / > 2.5% 偏空 🔴
- **美元指数 DXY**：反向相关
  - 数据源：`fin-data-fx`
  - 阈值：< 100 偏多 🟢 / 100-110 中性 🟡 / > 115 偏空 🔴
- **美国通胀（CPI/PCE）**：通胀 vs 实际利率赛跑
- **美联储政策路径**：降息周期 🟢 / 加息周期 🔴

**层 2 — 供需面（决定弹性）**
- **各国央行购金量**（WGC 季度数据）：连续季度净增持是核心驱动
- **黄金 ETF 持仓**（SPDR GLD / IAU 等）：散户/机构情绪
- **金矿供给**（年产量 ~3,500 吨，增量有限）
- **首饰消费**（中国 / 印度）+ **工业需求**（白银主要看光伏 / AI）

**层 3 — 价格信号（决定择时）**
- 现货：`fin-data-precious-metals`（伦敦金/银/铂/钯实时）
- 国内：`fin-data-spot-gold`（上金所 Au99.99）
- 比价：
  - 金/银比 > 90 → 银相对便宜 / < 50 → 银相对贵
  - 金/油比：地缘和资源博弈对照
- 技术面：200 日均线 / 关键支撑位

### 论点档案 schema（commodity 版）
```yaml
what: "黄金资产投资论点"
who: user
where_label: "GOLD"
why:
  - 核心论点 1（如：实际利率下行周期，黄金抗通胀）
  - 核心论点 2（如：央行购金 + 去美元化）
  - 核心论点 3（如：地缘溢价）
仓位策略: "X% 配置（资产配置而非主动博弈）"
预期 KPI:
  宏观:
    - 美国 10Y TIPS 实际利率 ≤ 2%
    - DXY ≤ 110
  供需:
    - 央行净购金保持正值
    - SPDR GLD 持仓不大幅流出
  价格:
    - 伦敦金现货保持 X USD/oz 之上
失败条件:
  - 实际利率快速突破 2.5%
  - DXY > 115 持续 3 个月
  - 央行连续 2 季度净减持
  - 价格跌破 200 日均线 + 关键支撑
```

### 输出（commodity-thesis-tracker 报告）
- 三层 KPI 当前值 vs 论点假设（带 🟢🟡🔴 flag）
- 关键宏观事件追踪（最近 30 天）
- 持仓建议：维持 / 加仓 / 减仓 / 出清

### 复盘节奏
- 月度（vs 股票季度）：商品价格波动快，盯紧 1 月一次
- 重大事件即时：美联储议息、CPI 数据、央行购金报告、地缘升级
- 季度：宏观大账核对（实际利率、DXY、ETF 持仓）

### 已知限制
- LLM 不擅长拍商品价格目标位，只列驱动因子让用户判断
- 无机构一致预期 EPS 对照（商品没有 EPS 概念）
- 严禁用 WebSearch 拿"金价目标位预测"，那些都是噪音

---

## §8 操作 6：fund-thesis-tracker（公募基金论点跟踪）

### 适用范围
- 公募基金（主动 / 被动 / 指数增强 / QDII / 主题）
- ETF
- ❌ **不适用于个股**（走 thesis-tracker）；不适用于黄金/商品（走 commodity-thesis-tracker）

### 为什么不能复用 thesis-tracker
基金没有"自己的"财报。它的"基本面" = **穿透到持仓的股票** + 基金经理风格 + 跟踪基准。

### 4 层穿透框架

**层 1 — 载体层（基金本身）**
- 净值：单位净值 / 累计净值 / 区间收益率
- 数据：`fin-data-fund-nav`
- 规模：份额变化（连续大幅赎回 = 🟡 信号）
- 风险：最大回撤 / 夏普

**层 2 — 持仓层（穿透，**最核心**）**
- **top10 重仓股**：每季度披露一次
- 数据：`fin-data-fund-portfolio`
- 检查项：
  - 主题契合度（持仓 vs 基金宣传主题）≥ 70% 🟢 / 50-70% 🟡 / <50% 🔴
  - 持仓集中度（top10 占比）：>80% 🟡（集中风险） / 40-80% 🟢 / <40% 🟡（过度分散）
  - 单股权重：>15% 🟡（重押风险）

**层 3 — 管理人层**
- 基金经理：姓名、任期、过往业绩、教育背景
- 数据：`fin-data-fund-basic` 的 manager 字段
- **重大风险信号**：经理变更（特别是创始经理离任）

**层 4 — 场景层（按基金类型分）**
| 类型 | 关键 KPI |
|---|---|
| 指数增强 | α 收益 vs 基准、跟踪误差 < 2% |
| 主动管理 | 风格漂移检测（重仓变化是否偏离原赛道） |
| 主题型 | top10 主题匹配率（金银珠宝基金 → 持仓应全是黄金/白银股） |
| QDII | 汇率敞口 + 国别配置 + 海外/A 股比例 |

### fund 专用三色 flag
| Flag | 触发 |
|---|---|
| 🟢 | 净值 ≥ 基准 + 主题契合 ≥ 70% + 经理稳定 |
| 🟡 | 短期跑输 / 持仓微调 / 主题契合 50-70% / 集中度过高 |
| 🔴 | 跑输基准 >10% / 主题契合 <50% / 经理变更 / 集中赎回 |

### 加分操作：fund-overlap-check（重叠度检测）
- 多只基金 + 已持个股之间是否过度集中某行业 / 某股票
- 例：金银珠宝基金重仓 600988（赤峰黄金）+ 用户自持兴业银锡 → 白银暴露双重叠加
- 例：高端制造基金重仓比亚迪 + 用户观察池有比亚迪电子 → 主题集中
- 用 fin-data-fund-portfolio 跨基金穿透对比

### 论点档案 schema（fund 版）
```yaml
what: "<基金名> 投资论点"
who: user
where_label: "<ts_code>"
why:
  - 选这只基金的核心理由（如：主题型→金银周期 / 指数增强→获取 α / QDII→海外暴露）
持仓上下文:
  - 与已持个股的关系（避免重叠 / 故意叠加？）
  - 与其他基金的关系（4 只基金间的主题分布）
预期 KPI:
  载体:
    - 1 年累计收益 ≥ X%
    - 最大回撤 ≤ X%
  持仓:
    - top10 主题契合度 ≥ 70%
    - 单股权重 ≤ 15%
  管理人:
    - 现任经理不变更
场景:
  - 主题型：主题股占比 ≥ 70%
  - 指数增强：α ≥ X%
失败条件:
  - 净值跑输基准 >10%
  - 持仓主题契合度 <50%
  - 现任基金经理离任
  - 连续大规模赎回（份额半年 -30%）
```

### 数据源
- `fin-data-fund-basic`（基金列表、管理人、份额）
- `fin-data-fund-nav`（净值）
- `fin-data-fund-portfolio`（**穿透 top10 重仓股，最关键**）
- `fin-data-dossier` 的 `fund-dossier` 端点（一次拿全套）

### 复盘节奏
- **季度**（基金披露持仓后约 1-2 周）：fund-thesis-tracker 全量
- **月度**：净值表现 + 经理变动检查
- **重大事件即时**：经理离任 / 大规模赎回 / 主题大幅偏离

### 已知限制
- 公募持仓季度披露，存在 1-2 月时滞
- 重仓 top10 之外的持仓不可见（除半年报/年报全持仓）
- QDII 海外持仓可能数据精度低

---

## §8 操作执行后的强制收尾

每次操作产出末尾必须有：

1. **`_sources` 列表**：每个数字所在的 fin-data 端点
2. **降级字段提示**：如 dossier 返回的 `_meta.failed_fields` 非空，明确告诉用户"X 项当前不可用"
3. **触发 🔴 的明确建议**：不要软话，直说"建议减仓"或"建议出清"
4. **下次复盘节奏**：thesis-tracker 季度复盘 / earnings-review 财报后即时 / valuation-review 半年 / sector 1 年

---

## §9 与现有 skill 的边界（路由纪律）

| 我做什么 | 用什么 skill | 不用什么 |
|---|---|---|
| 综述「看看 X」 | fin-data-dossier | 不用本 skill |
| 多源信号 / 共振 | dossier/stock-signals / fin-data-strategies | 不用本 skill |
| 短期动量 / 涨停异动 | fin-data-emo-mover / fin-data-stock-limit / fin-data-pool | 不用本 skill |
| 精确单字段（"PE 多少"） | fin-data-stock-daily-basic | 不用本 skill |
| **持仓中长期跟踪** | **本 skill / thesis-tracker** | — |
| **财报点评** | **本 skill / earnings-review** | — |
| **估值审核** | **本 skill / valuation-review** | — |
| **行业立论** | **本 skill / sector-deep-dive** | — |

---

## §10 用户前置准备

1. **持仓清单**：已在 goal #15 里登记
2. **论点档案**：每只持仓票需要一份 agim memo（thesis-tracker 强依赖）
   - 用 `mcp__imhub__save_memo` 写
   - schema 见 §3
3. **共识口径**：愿意接受卖方研报共识作为基准（用 fin-data-aspd-eps-forecast 拿）

---

## §11 已知限制

- DCF 参数 LLM 不拍数，列清单让人填
- 港股小盘股（如重庆机电）fina 接口经常无数据 → fallback 用 hk-daily 行情 + 公告关键词搜
- 美股研报覆盖弱，优先用 `fin-data-us-fina` / dossier `us-stock-dossier` 季报数据；勿路由 Finnhub
- WebSearch 严禁作为基本面来源（再次强调）

---

## 方法论来源

本 skill 的 4 个操作框架借鉴自 Anthropic 官方 `anthropics/financial-services` 仓库的：
- `earnings-reviewer/skills/earnings-analysis`
- `valuation-reviewer/skills/portfolio-monitoring`（thesis-tracker 主框架）
- `market-researcher/skills/comps-analysis`
- `market-researcher/skills/sector-overview`

但**改写为基于本地 fin-data 数据栈**，所有数据源从付费机构源（FactSet / S&P / Daloopa）替换为 fin-data 本地 API + Tushare；妙想（`mx_data` / `mx_search`）若环境提供妙想 MCP 且工具存在则可用，否则略过，不得当成必然可用。
