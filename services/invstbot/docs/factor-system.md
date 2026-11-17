# myfund 因子体系接入与「因子管理」设计文档

- 版本：v0.1（2026-09-07）
- 状态：实施说明（文档先行；后端/前端代码待实施）
- 决策（用户 2026-09-07）：Tushare 因子库**已购买、有权限**；数据策略**因子库优先、本地为辅**；
  对话以 `#因子` 消费；左侧管理菜单新增「因子管理」页（查看可调用因子：名称/介绍/来源）
- 关联清单：`docs/tushare-factor-commands.md`（Tushare 首批 26 因子）、`docs/local-factor-tags.md`（本地 10 类因子标签）

---

## 1. 目标与范围

1. 打通 Tushare 量化因子库（factor_list / factor_value）→ fin-data → myfund 的取数链路；
2. 定义本地因子数据的清洗规范（直供/自算/分位），作为「因子库优先、本地为辅」的落地口径；
3. 定义 `#因子` 命令的解析、取数与返回协议；
4. myfund-web 左侧管理菜单新增「因子管理」：展示可调用因子清单（因子名称/介绍/来源等），
   数据由后端管理 API 提供。

范围：A 股个股因子（Tushare 因子库当前仅 STK）；本地因子含基金/黄金/宏观等补充维度（另表）。
不含：策略回测、组合优化（后续可基于因子体系另立）。

---

## 2. 架构总览

```
对话/自动化分析（"分析 600519，#PEG因子"）
  → #因子 解析层（识别 #因子名，映射 factor_key）
  → fin-data（数据唯一入口，不直连 Tushare）
       ├─ /api/v1/tushare/factor/list    （因子目录，factor_list 落本地缓存）
       ├─ /api/v1/tushare/factor/value   （因子值，factor_value，按日增量缓存）
       ├─ 本地因子层（daily_basic/fina_indicator 直供；kline 自算；分位计算）
  → 返回因子快照（值/历史序列/横截面分位）→ 主代理/子代理纳入分析
  → myfund-web「因子管理」：/api/admin/factors 读因子目录（tushare+本地合并清单）
```

## 3. Tushare 因子调用规范（已购，优先）

### 3.1 factor_list（因子目录）
- 参数：factor_name / asset_type(STK) / factor_type；一次可取全量（202 因子，9 类）；
- 返回：factor_name / asset_type / factor_type / factor_desc（含算法逻辑全文）；
- 调用方式：**低频（如每周或人工触发）**拉取全量落本地目录 JSON（见第 7 节），
  管理页与 `#因子` 解析均读本地目录，不实时打 Tushare；
- 建议同步脚本：`scripts/sync_tushare_factors.py`（fin-data 内），输出
  `factors/tushare_factor_catalog.json`：{ factor_name, factor_type, factor_desc, enabled }。

### 3.2 factor_value（因子值）
- 参数：ts_code / factor_name / trade_date / start_date / end_date；ts_code 与 factor_name 至少一个；
- 返回：长表 factor_name, ts_code, trade_date, factor_value（float）；可按 (trade_date, factor_name)
  pivot 成宽表（列=股票）做横截面对比；
- **限量：单次最多 6000 条** → 分页策略：
  - 全市场单因子单日：全市场 ~5400 只 < 6000，一次可取；
  - 单标的单因子历史：逐日或按 (start,end) 循环（6000 条 ≈ 24 年日频，一般一次够）；
- 更新节奏：每日 **18:30–19:30** 更新当日值 → 本地按 trade_date 增量缓存；
  分析结果必须携带 as_of 与"因子值日更、非实时"标注；
- fin-data 代理端点（建议）：
  - `GET /api/v1/tushare/factor/list?factor_type=`
  - `GET /api/v1/tushare/factor/value?ts_code=&factor_name=&trade_date=&start_date=&end_date=`
  - 代理内做：权限校验（因子库已购）、限量循环、本地缓存（MySQL 表或文件）、分位计算（可选参数 `with_pct=true`）；
- 缓存表建议：`factor_cache(trade_date, factor_name, ts_code, factor_value, fetched_at, PK(trade_date,factor_name,ts_code))`；
- 调用示例（fin-data 侧直连 Tushare SDK 时）：
  ```python
  pro = ts.pro_api()                       # token 已在 fin-data .env
  lst = pro.factor_list()                  # 目录全量
  df  = pro.factor_value(trade_date='20260904', factor_name='pegh5')   # 全市场单日
  df2 = pro.factor_value(ts_code='600519.SH', factor_name='pegh5',
                         start_date='20250801', end_date='20260907')    # 单标的历史
  ```

### 3.3 调用细节与容错（fin-data 代理实现要求）

- **入参校验**：ts_code 与 factor_name 至少传一个，否则 400；factor_name 需在本地目录中存在
  （防任意串）；trade_date 格式 YYYYMMDD；
- **返回字段**：factor_name, ts_code, trade_date, factor_value；值可能含 null（当日停牌/新股无值）——
  null 保留原样返回，禁止本地填充 0（0 会污染分位）；
- **限量**：单次 ≤6000 条；代理内按 (trade_date × factor_name) 校验行数，超限自动按 ts_code 分页循环
  （每次 1000~2000 只）拼接，避免调用方感知分页；
- **频限与错误**：Tushare 对因子库接口有积分频限；HTTP 429/403/频限错误 → 退避重试（≤3 次），
  仍失败返回结构化错误（code=tushare_rate_limit），**禁止吞错伪装成"当日无因子值"**；
- **日更窗口**：每日 18:30–19:30 更新当日值；19:00 前调用当日 trade_date 可能为空 →
  代理按交易日历自动回退到最近有值日期，并返回实际 as_of；
- **缓存写策略**：命中缓存（同日同因子）直接返回；未命中按需拉取并写 factor_cache，
  下次同参数免再打 Tushare（控制日调用量与积分消耗）。

## 4. 本地因子数据与清洗规范（辅助，因子库缺项时用）

### 4.1 三层本地取数
1. **直供层**（零计算）：daily_basic（PE/PB/PS/股息率/市值/换手）、fina_indicator（ROE/毛利率/净利率/
   负债率/yoy 族）、stk_factor（RSI 等技术指标）、moneyflow/margin/cyq_*/stk_holder*/report_rc 等；
2. **自算层**（轻量计算，放 fin-data 或专用计算模块）：
   - 动量族：前复权 kline 计算 return_{21,63,126,252}d = Π(1+r)-1；
   - 波动族：收益 std_{21,252}d；夏普 = mean/std（60/750d）；
   - Beta：个股与沪深300（000300.SH）kline 的 250d 协方差/方差；
   - RSRS：18d OLS(high~low) 斜率 / 200d 标准化；
   - 换手偏离 bias_turn_21d_252d、amount_ma_20d；
3. **横截面层**：当日全市场快照算 pct_rank（市场/行业），按日缓存分位结果，避免重复全表扫描。

### 4.2 清洗规则（本地自算/直供统一执行）
1. **复权一致性**：动量/波动/Beta/RSRS 一律用前复权序列（复权因子 adj_factor），除权除息日不产生假跳变；
2. **停牌/缺失**：kline 缺失日不参与窗口计算；连续停牌超过窗口者标 `DATA_GAP`，禁止用前值填充冒充；
3. **去极值**：横截面分位前对极端值（如异常 10 倍涨跌、错误字段）按 M±5σ 或分位数截断剔除后再排位；
4. **标准化（如需要）**：跨因子比较用 z-score 或分位；单因子解读用原始值+分位双口径；
5. **口径标注**：每因子返回自带口径字段（如 pegh5=5Y EPS 复合 PEG；本地 PEG=PE÷yoy 近似），
   禁止混比；与 Tushare 同名因子并行存在时优先 Tushare（决策：因子库优先）；
6. **质量校验**：抽样比对本地自算 vs Tushare 因子值（return_252d/roe 等），误差 >1% 记告警并停用该
   本地实现，改用因子库；
7. **来源与 as_of**：每个因子快照带 source（tushare/local_direct/local_calc）与 as_of（数据日期），
   无来源数值不得进入分析结论。

### 4.3 本地因子目录

本地因子（直供/自算/分位层）在 `docs/local-factor-tags.md` 已盘点 10 类；接入时为其维护同构目录
条目（factor_key/factor_name/介绍/来源=local/类型=direct|calc/分类），与 Tushare 目录合并成一个
「可调用因子目录」（见第 7 节），由「因子管理」页展示。

### 4.4 本地自算因子清洗流水线（每因子一条，伪代码级）

动量族 return_Nd（N∈{21,63,126,252}）：
```
kline_hf = kline(ts_code, hfq=adj_factor)          # 前复权日线
r = kline_hf.close.pct_change()                     # 日收益
out = (1+r).rolling(N).apply(np.prod) - 1           # N 日累计
缺失：窗口内停牌日 > N/2 → 该日值为 null（DATA_GAP），不填充
```
波动/夏普：同上取 r，`r.rolling(N).std()*sqrt(252)`（年化可选）；夏普=rolling mean/std（N=60/750）。
Beta（对沪深300）：
```
idx = kline('000300.SH', hfq)                       # 基准同源
cov/var 于 250d 滚动窗口 → beta；指数停更日与个股对齐后计算
```
RSRS：`OLS(high ~ low, 18d).slope` 滚动，再对 200d 斜率做 z 标准化（口径与 Tushare 一致需抽样校准）。
换手偏离 bias_turn_21d_252d：`avg_turnover(21d)/avg_turnover(252d) - 1`。
横截面分位：对当日全市场某因子值 → 剔除 null/去极值（M±5σ 或 1%/99% 截断）→ rank → pct_rank
（market 与 industry 两口径，industry 用申万一级）。
输出统一列：ts_code / trade_date / value / pct_market / pct_industry / flags(DATA_GAP|EXTREME)。

### 4.5 直供字段清洗要点（daily_basic / fina_indicator 等）
- 数值单位统一（市值：万元→元 或统一口径展示）；负值字段（如负 ROE）保留原值不截断；
- 财报类因子存在**披露滞后**：fina_indicator 按报告期落地，使用时应带 report_date 口径，
  禁止把最新报告期数据当"当日"值参与日频分位（需先做报告期→生效日映射）；
- yoy 类字段（净利/营收/ROE 同比）在年报/一季报披露月会出现跳变，属真实数据，不做平滑。

### 4.6 本地与 Tushare 并行处置（决策：因子库优先）
- 同一投资含义两端都有（ROE/PE/动量…）：目录标记 source=tushare（主）+ local（备用）；
  `#因子` 默认走 Tushare；Tushare 失败/缺值/超限时自动降级 local（带降级标记）；
- 抽样对账：每季度用 20 只样本股比对 tushare vs local 同因子值，偏差 >1% 记告警；
  持续偏差的 local 实现停用，仅保留 Tushare 口径（避免双口径漂移）。

## 5. 首批可调用因子

- **Tushare 因子库优先**：`docs/tushare-factor-commands.md` 首批 26 个（P0 12：EP/PEG5Y/PEG/净利增速/
  60日动量/年动量/RSRS/RSI/波动率/Beta/夏普/换手率）——因子库已购，全量可取；
- **本地因子**：`docs/local-factor-tags.md` 10 类中"直供+自算"层（估值/质量/成长/资金/两融/筹码/股东/
  一致预期/基金黄金/宏观）作为补充——用于 Tushare 因子库未覆盖的维度（资金流、两融、筹码、宏观等）。

## 6. `#因子` 消费协议（复用既有 # 语法设计）

- 解析：请求预处理识别 `#因子名`（白名单来自可调用因子目录的 display 名，如 #PEG因子/#EP因子/#RSRS），
  多个因子并列解析为多任务（并行取数）；
- 取数：fin-data 因子端点（Tushare 优先；目录标记 source=local 的走本地层）；
- 返回快照（供主代理/子代理）：
  ```json
  { "factor_key": "pegh5", "display": "#PEG5Y因子", "source": "tushare",
    "ts_code": "600519.SH", "current": 1.24, "pct_rank_market": 0.83, "pct_rank_industry": 0.91,
    "series": [{"trade_date":"2026-09-04","factor_value":1.24}],
    "as_of": "2026-09-04", "note": "5Y EPS 复合 PEG，官方取负值+截面排名；因子值日更" }
  ```
- 挂接：估值因子→STOCK_ANALYSIS_GUIDE E 模块；动量/波动→D；质量/成长→F；资金/筹码→G；
  因子只作量化证据维度，须与基本面/事件交叉，禁止单因子下结论。

## 7. 「因子管理」管理页需求

### 7.1 入口与位置
- myfund-web 左侧管理菜单新增「因子管理」（与 模型/子代理/自动化引擎/guides 等并列，Sidebar.jsx）；
- 路由 `/admin/factors`，页面 `src/pages/FactorsAdmin.jsx`；
- 风格与现有管理页一致（简洁表格、去分隔线、tokens.css 配色、紧凑平铺）。

### 7.2 页面内容（至少）
| 列 | 说明 |
|---|---|
| 因子名称 | 展示名 + factor_key（如 #PEG5Y因子 / pegh5） |
| 介绍 | factor_desc（Tushare 因子：官方算法逻辑；本地因子：含义/口径说明） |
| 来源 | tushare / local（直供/自算） |
| 分类 | 价值/成长/质量/动量/反转/风险/流动性/规模/Alpha101（Tushare 9 类）或本地用途分组 |
| 可用性 | enabled（是否已接入可消费） |
| 数据日期 | 最近因子值 as_of（可选，反映日更状态） |

### 7.3 数据源与后端 API
- 权威清单：本地合并目录 JSON（服务端维护，脚本可更新）：
  - `services/invstbot/data/factors/factor_catalog.json`（或 myfund 可读位置）：
    `[{factor_key, display_name, description, source: tushare|local, factor_type, calc_type, enabled, as_of_note}]`；
  - Tushare 条目由同步脚本从 factor_list 生成（第 3.1 节）；本地条目人工/脚本维护（第 4.3 节）；
- 后端：`app/factors_files.py`（或并入现有 admin 模块）：
  - `GET /api/admin/factors` → 全量目录（按 source/type 过滤参数）；
  - `GET /api/admin/factors/{factor_key}` → 单条目详情；
  - `POST /api/admin/factors/{factor_key}/toggle` → 启停（enabled）（可选，v1 可只读）；
  - 注册进 main.py（仿 agents_files/guides_files）；
- 前端：`api/client.js` 增加 `factorsApi`（仿 subagentsApi/guidesFilesApi）。

### 7.4 权限
- 仅管理员（AdminUser 依赖，同其它 /api/admin/*）。

## 8. 验收

1. 目录：/api/admin/factors 返回 Tushare 202+本地因子的合并清单，字段含名称/介绍/来源/分类；
2. 页面：左侧菜单出现「因子管理」，/admin/factors 表格渲染名称/介绍/来源，可检索；
3. Tushare 调用：fin-data factor/value 端点按 factor_name+trade_date 拉全市场单日成功（≤6000 条）；
4. `#因子` 冒烟：对话"分析 600519，#PEG因子 #EP因子"→ 取到 tushare pegh5 + 本地 EP 并纳入分析；
5. 口径：本地直供/自算值抽样 vs Tushare 因子值误差 <1%（差异项停用本地、走因子库）。

## 9. 风险与约束

- **因子库权限**：已购；注意每日更新 18:30 后生效，盘中取到的是前一日值（as_of 必须展示）；
- **积分/限量**：factor_value 单次 6000 条；批量场景按日期×因子分页，控制日调用量；
- **A 股限定**：因子库仅 STK；港股/美股分析不显示 tushare 因子，走本地（hk_fina_indicator 等）；
- **口径混用**：本地与 Tushare 同名字段（ROE/PE）并存时以"因子库优先"为准，目录中来源字段区分；
- **管理页数据新鲜度**：目录 JSON 为低频同步物，页面显示"同步于 as_of"提示，避免误导。

## 10. 待办（实施顺序）

1. [文档] 本设计定稿（本节起）→
2. [后端] factor_catalog.json 种子（tushare 首批 26 条目手工/脚本生成 + 本地因子条目）+
   `/api/admin/factors` API →
3. [前端] FactorsAdmin.jsx + 路由 + Sidebar 菜单 + client.js →
4. [fin-data] factor/list、factor/value 代理端点 + 缓存 + 分位（含同步脚本）→
5. [#因子] 解析层 + fin-data 取数接线 + guide 挂接 → 冒烟验收。
