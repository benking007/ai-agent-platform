# 条件选股产品能力接入方案（harness 层可消费）

> 日期：2026-09-09
> 背景：myfund 本地 screen 模板已退役（de3e2a1，2026-09-09 15:11，"feels like guesswork"）。选股能力收敛到 fin-data 两条通道：海通 conditions（实时转发，dashboard 在用）与本地 screen_executor（引擎在，无消费方）。
> 决策：短期落地海通 conditions 通道并修复复合条件透传；中期（本地 screen_executor 回归）hold 下次再议；选股不作为独立入口，作为 harness 层可消费的产品能力；同步建 badcase 复盘机制。
> 本文档为架构方案，确认后再落地。

## 一、能力地图：海通 conditions 通道盘点

### 1.1 链路

dashboard conditions 页 / myfund harness → fin-data `GET /api/v1/realtime/conditions` → mall.95579.com（海通选股平台，实时，不落库）。

### 1.2 预设策略（42 个，分 6 组）

| 组 | 策略 |
|---|---|
| 技术形态 | box_breakout 箱体突破、laoya_head 老鸭头、w_bottom W底、chushui_furong 出水芙蓉、duofang_pao 多方炮、macd_gold_volume MACD金叉量价齐升 |
| 均线/MACD/BOLL | ma_bull_align 多头排列、ma_converge 粘合、ma_5_cross_10 金叉、price_above_250ma、macd_timed、boll_timed |
| 估值/基本面 | low_pb_pe、pe_positive、pe_range、pb_range、profit_growth、earnings_jump、roe_consecutive、gross_margin_consecutive、revenue_growth_consecutive、asset_liability_consecutive |
| 新高新低/涨跌幅 | new_high、new_low、change_consecutive_above_5、change_consecutive_below_5、change_consecutive_0_5、change_consecutive_neg5_0 |
| 市值/量价 | float_cap_range、float_share_range、volume_ratio_range、turnover_consecutive、chip_profit_range |
| 主题概念 | inst_research 机构调研、ah_premium AH股比价、pv 光伏、brain_machine 脑机、storage 储能、ai_agent AI智能体 |

### 1.3 参数化能力（fin-data 解析层已实现，q 原文可带参）

| 策略 | 可参数 | 默认 |
|---|---|---|
| new_low | n 日内 | 创历史新低5日内 |
| profit_growth | 连续 n 年大于 x% | 3年>10% |
| pe_range / pb_range | n-n1（小数可） | 10-30 / 3-10 |
| volume_ratio_range | n-n1 | 1.5-3 |
| turnover_consecutive | n 天 x%-x1% | 1天1%-5% |
| float_cap_range / float_share_range | x-x1 亿 | 50-200亿 / 5-10亿 |
| chip_profit_range | x%-x1% | 10-30% |
| roe/gross_margin/revenue_growth/asset_liability | n 年 x%-x1% / >x% / <x% | 3年5-15% 等 |
| change_consecutive_* | n 天 | 5 天 |
| boll_timed | n 分钟 + 中/上轨，或 日/周/月线 | 60分钟上轨 |
| macd_timed | n 分钟/周期 + 金叉/上升/底背离 | 日线金叉 |

### 1.4 复合条件能力（实测关键结论）

- fin-data 关键词解析层（resolve_q_to_strategy）：39 组关键词/正则，**最长匹配只返回一个策略**，复合句会被静默降级成单条件（如 "20日新高+量比+振幅" → 只发"创历史新高5日内"）
- 海通上游本身**能解析自然语言复合表达**（实测）：透传 "近20个交易日收盘价创最高且今日量比大于2倍" 返回 50 只且条件真实成立（列名含"区间收盘价:后复权创阶段新高20 60"、"量比[日期]"）；对照乱码查询返回 0 只，证明是真解析非兜底
- 结论：**瓶颈在 fin-data 解析层截胡，不在海通能力**。修复 = 检测复合意图时放行透传

### 1.5 检索死角（agent 找不到能力的根因，实测）

- fin-data catalog 429 端点**含** conditions（title "Api Realtime Conditions"，purpose 含"条件选股"）
- 搜"选股/条件选股"能命中（score 40），但 agent 自然表达"扫描/新高/量比/全市场/选股器"全部 matched=0（实测）
- 根因：_search_terms 整句+空格分词做子串匹配，无中文分词、无同义词扩展；conditions 端点字段无"新高/量比/扫描"字样
- 叠加 chat.py:806 系统约束"不得用 fin_data_query 拉取全市场长表"（为防 Tushare 长表设计的），agent 对"全市场扫描"直接自我设限

## 二、目标架构：agent 如何消费

### 2.1 设计原则

1. 选股 = 一个**产品能力端点**（harness 工具），不是独立入口
2. 自然语言 → 结构化选股契约（ScreenSpecV1 风格）→ 执行器路由（海通透传 / 本地 screen_executor）
3. 契约与执行解耦：用户需求语义在契约层，跑哪个源在执行层
4. 一切不确定性走 badcase 落盘，不静默降级

### 2.2 契约：ConditionalScreenRequestV1（新）

```json
{
  "schema_version": 1,
  "scope": {"market": "A", "symbols": []},
  "operator": "AND",
  "conditions": [
    {"field": "close_vs_high_20d", "op": "gte", "value": 1.0},
    {"field": "volume_ratio_5d", "op": "gt", "value": 1.5},
    {"field": "amplitude_5d", "op": "lte", "value": 10}
  ],
  "sort": {"field": "volume_ratio_5d", "direction": "desc"},
  "limit": 50
}
```

复用 screen_spec.py 已有 PredicateOp/PredicateWindow/PredicateUnit 类型体系（退役保留的契约校验模块），不另造轮子。

### 2.3 三层流水线

```
用户自然语言（chat / automation）
   │
   ▼
[L1] 意图 + 选股语义解析
     - 是否选股意图（scan/筛选/选股/新高/放量/突破…）
     - 抽条件 → 结构化契约（条件拆解、参数归一、单位对齐）
     - 实现：LLM 小模型判语义 + 本地字段词典校验（两段式，LLM 不裸奔）
   │  产物: ConditionalScreenRequestV1 或 badcase
   ▼
[L2] 执行器路由（确定性）
     - 契约内全部字段 ∈ 海通可表达集 → 生成海通 query（单条件=预设，复合=透传原文）
     - 部分字段仅本地可算 → 标记 fallback_screen_executor
     - 完全不可表达 → 结构化拒绝 + 说明缺口 → badcase
   ▼
[L3] 执行与回写
     - 海通：GET /api/v1/realtime/conditions（strategy 或 q 透传）
     - 本地（中期）：screen_executor
     - 结果限条数（≤100）回 harness，附 as_of/fetched_at
```

### 2.4 海通查询文本生成（L2 核心）

策略映射表：条件字段 → 海通 query 模板（42 预设全覆盖）。
复合表达生成：把结构化条件按海通可识别措辞拼成自然语言（用海通实测验证过的句式："近{n}个交易日收盘价创最高且量比大于{x}"），**含"且"即透传，不进 resolve_q_to_strategy**。
生成前校验：条件值域合法性（海通能理解的措辞/范围），避免生成海通无法解析的句子 → 生成失败进 badcase。

### 2.5 harness 工具形态

新增工具 `stock_screen`（agent_tool_registry 注册，模式同 fin_data_query）：
- 入参：自然语言 query（或契约 JSON）
- 内部走 L1→L2→L3
- 返回：命中列表（限 100）+ 执行说明（用的哪个源、as_of）+ 未满足点（若有）
- 工具描述里写清能力边界（海通实时/本地 T+1），避免 agent 幻觉
- chat.py:806 那条"不得拉全市场长表"约束文本改为指向 stock_screen（选股走专用工具，不走 fin_data_query 拉长表）

### 2.6 catalog 修复（检索死角，必须做）

1. FIN_DATA_INDEX.md / FIN_DATA_CATALOG.json 的 conditions 端点补 search 字段：别名（新高、放量、量比、突破、选股器、扫描、全市场）、use_cases 补"选股 筛选 扫描"
2. _search_terms 增加同义词组扩展（中文，轻量实现）：{新高: 创高/突破}, {选股: 筛选/扫描/条件}, {量比: 放量} 等，纯本地词典不做分词依赖
3. 验证用例：搜"扫描 新高 放量"必须能召回 stock_screen/conditions（加测试）

## 三、badcase 机制（长期，可复盘）

### 3.1 目标

把"用户需求中无法被满足的点"结构化落库，供管理后台定期复盘，驱动词典/模板/执行器迭代。不是日志流水，是带标签的缺陷样本。

### 3.2 落点

fin-data 侧新增表（或 myfund 侧，取决于复盘面）：

```sql
CREATE TABLE screen_badcase (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL,            -- 北京时
  user_id INTEGER,                     -- 匿名可空
  surface TEXT NOT NULL,               -- chat / automation / dashboard
  trace_id TEXT,
  raw_query TEXT NOT NULL,             -- 用户原话
  stage TEXT NOT NULL,                 -- intent_parse / executor_route / upstream_reject / empty_result
  fail_code TEXT NOT NULL,             -- 枚举
  reason TEXT,                         -- 人读描述
  parsed_contract TEXT,                -- L1 产物（有则留）
  upstream_response TEXT,              -- 执行器原始返回（有则留）
  reviewed INTEGER DEFAULT 0,          -- 后台已复盘标记
  review_note TEXT
);
```

### 3.3 fail_code 枚举（初版）

- intent_unknown：判定不了是否选股意图
- field_unsupported：条件字段海通/本地均不可表达
- value_out_of_range：值域超出海通理解
- composite_untranslatable：复合条件拼不出海通能懂的句子
- upstream_reject：海通报错/超时/异常
- empty_result：可执行但 0 命中（可能条件过严，需人工判断是否 badcase）
- policy_blocked：被 automation 策略门拦截（合法拒绝不算 bad，标记为 info）

### 3.4 埋点位置

- L1 解析失败/不确定 → badcase(intent_parse)
- L2 生成失败 → badcase(executor_route / composite_untranslatable / field_unsupported)
- L3 上游异常 → badcase(upstream_reject)
- L3 返回 0 → 记录为候选 empty_result（低置信，不自动判 bad）

### 3.5 管理后台页（dashboard）

- 入口：dashboard 新增 page_badcase.js（菜单"选股复盘"）
- 列表：时间/来源/原话/fail_code/是否已复盘，筛 review 状态
- 详情：看 parsed_contract、上游响应
- 操作：标记已复盘 + 写 review_note（人工结论：补词典/加策略/海通侧问题/误报）
- 数据源：fin-data 新端点 `GET /api/v1/admin/screen-badcases?reviewed=&fail_code=&from=&to=` + `POST .../review`（admin 权限，复用 hard_rules 同款 admin 鉴权）

### 3.6 复盘节奏建议

- 每周一次：按 fail_code 聚合未复盘记录，Top 缺陷 → 决策动作（补关键词/修模板/加字段/换执行器）
- 复盘动作本身更新 FIN_DATA_INDEX / 词典 / 模板后，对应 badcase 标记 reviewed 闭环

## 四、落地顺序（确认后执行）

| 步 | 内容 | 验收 |
|---|---|---|
| P1 | realtime_conditions 解析层修复：复合意图（含"且/和/同时"或多个条件词）放行透传，不做单策略截胡 | 实测 "20日新高+量比+振幅" 语义正确返回；原单条件用例不回归 |
| P2 | catalog 检索修复：conditions 补 search 别名 + 同义词扩展 + 测试 | 搜"扫描 新高 放量"召回 stock_screen/conditions |
| P3 | 新增 stock_screen 工具（L1 LLM 解析 + L2 海通生成/透传 + L3 执行回写）；chat.py:806 约束改指工具 | chat 实测：自然语言选股需求 → 命中列表 + 执行说明；不满足点进 badcase |
| P4 | screen_badcase 表 + 埋点 + fin-data admin 端点 | 手工制造失败场景 → badcase 落库可查 |
| P5 | dashboard page_badcase 页 | 列表/详情/标记复盘 走通 |

P1/P2 是纯 fin-data/myfund catalog 修复，独立可先行；P3 依赖 P1/P2；P4/P5 可并行。

## 五、风险与边界

1. 海通第三方依赖：实时转发不稳定/限流/改版 → 上游异常进 badcase + 工具描述声明"实时数据源为海通，可能延迟/受限"
2. LLM 解析不裸奔：L1 的 LLM 输出必须过字段词典校验（screen_spec 契约校验），非法字段/值直接结构化拒绝，不猜
3. 复合透传可能生成海通不懂的句子 → L2 生成失败即 badcase，不静默返回空
4. 全市场长表泄漏 → stock_screen 强制 limit≤100；工具描述明确"返回候选列表，不返回全量"
5. 与 automation 策略门兼容：stock_screen 挂 market_quotes 组（与 conditions 一致），automation 角色策略不额外放开，避免自动化滥用
6. 中期（本地 screen_executor 作为第二执行源）本次不做，契约层已预留 field 可表达性标记，届时只加执行器分支

## 六、改动文件清单（预估）

- fin-data services/realtime_conditions.py：解析层复合透传 + query 生成辅助
- fin-data services/（新）condition_contract.py：L1 契约结构 + 海通可表达性映射（或并入现有）
- fin-data app/（新或现有 admin 路由）：screen-badcase 读写端点
- fin-data 表迁移：screen_badcase
- myfund app/fin_data_catalog.py / FIN_DATA_CATALOG.json：检索别名 + 同义词
- myfund app/agent_tool_registry.py / agent_tools.py：stock_screen 工具注册
- myfund app/chat.py：806 行约束文本改指 stock_screen
- apps/dashboard static/findata/page_badcase.js + server.py：复盘页 + 代理
