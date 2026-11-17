# myfund 自选升级：「我的自选」+ 自选基金 + 净值估算引擎

> 日期：2026-08-29
> 状态：**已实施完成（2026-08-30 00:1x）**——后端估算引擎+API+前端双 tab 已落地，服务已重启生效；遗留风险见下
> 需求来源：用户 2026-08-29 需求（含完整净值估算算法框架）

## 一、需求

1. 自选股升级为「我的自选」
2. 「我的自选」页面含「自选股」「自选基金」两个 tab 切换，样式对齐 Settings 的「消息/人设」tab（`.auto-tabs / .auto-tab.is-on`，automations.css）
3. 自选基金 = 自选场外基金，整体结构与自选股类似（添加/删除/分组体系复用）
4. 自选基金表格字段：基金代码/名称、最新净值/日期、日涨跌/涨幅、净值估算、最近 3/6/12 个月收益率
5. 净值估算：按用户提供的九类算法框架全类型覆盖（被动指数/指数增强/行业主题/黄金商品/QDII/FOF/债券/货币/主动权益兜底）

## 二、现状与数据源（实测 2026-08-29）

### 已有代码
- 后端 `services/invstbot/app/watchlist.py`：已支持 `type=fund` 的 CRUD/分组/去重；`quotes.py` 的 `to_quote_symbol`/`quote_kind` 已识别 fund 类型（场内逻辑，拉腾讯 sh/sz 行情，不能用于场外净值）
- 前端 `apps/myfund-web/src/pages/Watchlist.jsx`：单视图自选股（分组下拉 + 行情表 + 自动化卡片）；`AddSymbolModal.jsx` 支持 fund 类型 badge；`Settings.jsx` 有「消息/人设」tab 参考（`TABS` + `auto-tabs ntf-tabs`）

### 数据源（全部实测可用）
| 源 | 端点 | 用途 |
|---|---|---|
| iFund :8003 | `GET /api/fund/{code}` | 详情：fund_type（non_stock 等）、benchmark、holdings（前十大，含 hold_ratio/申万 sw_l1-l3）、ai.fund_kind（sector 等行业主题识别）、ai.top10_ratio / top_theme_share |
| iFund :8003 | `GET /api/fund/{code}/holdings` | `{quarters, quarter, holdings[]}` 持仓季度明细（hold_ratio、sw_l1、holding_type） |
| iFund :8003 | `GET /api/fund/{code}/nav?limit=` | `{items:[{date,nav}]}` 升序；**nav 实为累计净值** |
| fin-data :8000 | `/api/v1/tushare/fund/nav?ts_code=000001.OF&limit=N` | 单位净值 unit_nav + 累计净值 accum_nav + nav_date（**收益率/估算基准用**） |
| fin-data :8000 | `/api/v1/tushare/fund/portfolio?ts_code=` | 季报全持仓（stk_mkv_ratio 等，500 条），可汇总股票总仓位 |
| fin-data :8000 | `/api/v1/realtime/quotes?symbols=sh000300,sh600519,...` | 腾讯实时（指数+个股实时价/涨跌幅），估算行情源 |
| fin-data :8000 | 指数/行业指数日行情（index-quote/index-sector） | 行业指数代理（盘后基准）；盘中可尝试腾讯行业指数代码 |
| tasksdk | `app/tasksdk/api.py fund()/quote()/kline()` | 既有封装可复用（fund 优先 iFund 回退 Tushare） |

注意：iFund nav 是累计净值；估算基准应取 **Tushare 单位净值**；收益率（3/6/12 月）用**累计净值**（规避分红扰动）。

## 三、后端设计

### 3.1 净值估算引擎 `services/invstbot/app/fund_estimate.py`（新建）

```
fund_estimate.estimate(code) -> {
  "code", "name", "nav_prev", "nav_date",        # Tushare 单位净值（昨日/最近披露）
  "est_nav", "est_change_pct", "est_time",       # 估算净值/涨跌幅/行情时间
  "strategy",                                     # 命中策略路由名（passive/enhanced/sector/equity/bond/money/gold/qdii/fof/none）
  "breakdown": {"top10": .., "industry": .., "market_adj": .., "bond": .., "cash": .., "fx": ..},  # 贡献分解（可解释输出）
  "alpha", "confidence",                          # 时间衰减系数等
  "disclaimer": "净值估算仅供参考，实际涨跌幅以基金公司公布为准，不构成投资建议",
  "source": "ifund|tushare", "asof": .., "error": null
}
```

核心流程（用户框架 → 数据映射）：
1. **类型识别**：名称关键字（ETF/指数/联接/行业主题）+ iFund `fund_type` + `ai.fund_kind` + benchmark 解析 + holdings 行业集中度
2. **数据装载**：
   - 前十大重仓：iFund detail.holdings（hold_ratio、sw_l1、asset_code）；股票总仓位 S_eq：优先 iFund detail 字段或 Tushare portfolio 汇总，兜底 top10 占比外推
   - 历史净值：Tushare fund/nav（unit_nav 作基准 NAV_prev；accum_nav 算收益率）
3. **实时行情**：realtime-quotes 批量拉（重仓股 sh/sz 前缀 + 跟踪/代理指数：沪深300=sh000300、中证500=sh000905、创业板=sz399006、上证=sh000001、中证转债=sh000832 等）；黄金 Au99.99、商品期货主力、美元兑人民币、海外指数期货按类路由
4. **分策略公式**（按用户框架落地）：
   - 被动指数：`R_est = w_stock×r_index + w_cash×r_cash`（ETF 联接 w=92%，股票 ETF 场内 99.5%）
   - 指数增强：`R_est = r_index + θ×Σp_i(r_i−r_index)/Σp_i`，θ∈[0.3,0.6]
   - 行业主题：`R_est = R_eq×S_eq + R_bond×B + R_cash×C`，`R_eq = [P_top×R_top + (S_eq−P_top)×R_ind]/S_eq`；多行业 `R_ind=ΣH_j r_ind,j/ΣH_j`；大盘修正 `+κ(R_market−R_ind)`，κ∈[0.1,0.3]
   - 主动权益兜底：`R_base = Σp_i r_i + (S_eq−Σp_i)×R_proxy + B×R_bond_proxy + C×r_cash`；代理指数按风格（大盘=300/中盘=500/小盘=1000/科技=创业板）;大盘修正 κ=min(0.5,max(0,1−P_top/S_eq))；时间衰减 α=max(0.4, 1−τ/120)
   - 黄金/商品：`w_gold×r_Au9999(+r_usdcny 若 QDII 伦敦金)`
   - QDII：`w_eq×(r_overseas_last + r_futures_intraday) + w_fx×r_usdcny`；港股 QDII 用恒指盘中
   - FOF：季报底层基金权重 × 底层估算（递归，depth≤2，底层无估算用跟踪指数/同类指数）
   - 债券：`−D_mod×Δy×100 + YTM/365`（10 年国债收益率变动；纯债）；可转债 `w×r_中证转债`；债指基金 `w×r_bond_index`
   - 货币：`R_est ≈ 七日年化/365`（万份收益口径）
5. **修正与校准**：时间衰减 α、大盘修正 κ、EWMA 偏差校准（第一版落表结构，偏差回填后启用）
6. **缓存**：`fund_estimate_cache` 表（code, nav_prev, est_json, updated_at, asof）；盘中分钟级刷新（STALE_SECONDS 建议 60-300s），盘后净值公布后失效

### 3.2 自选基金数据 API `services/invstbot/app/fund_nav.py`（新建，或并入 watchlist）

- `GET /api/watchlist/funds?group_id=`：自选基金列表（type=fund 条目）+ 每只：`{nav, nav_date, change, change_pct, est:{est_change_pct, est_time, disclaimer}, ret_3m, ret_6m, ret_12m}`；收益率由 Tushare 历史累计净值计算（3/6/12 月：取 N 个自然月前对应净值，无则取最近可用）
- `GET /api/watchlist/funds/{code}/estimate`：单只估算详情（含 breakdown，供悬浮/详情展示）
- 刷新策略：与自选股 quote_cache 类似——列表接口检查 stale → 异步 create_task 刷新估算与净值；前端 5s 轮询（复用现有模式）

### 3.3 表结构（db.py 新增，幂等建表）
- `fund_nav_cache(code PK, name, nav, nav_date, unit_nav, accum_nav, change, change_pct, ret_3m, ret_6m, ret_12m, updated_at)`
- `fund_estimate_cache(code PK, strategy, nav_prev, est_nav, est_change_pct, est_time, breakdown_json, alpha, confidence, updated_at)`
- `fund_estimate_error(code, date, est_pct, actual_pct, err, created_at)`（偏差监控，二期校准）

## 四、前端设计（apps/myfund-web）

1. `Watchlist.jsx`：
   - 页面标题改「我的自选」（`dashboard.title` → 新增 i18n key 或直接改文案）
   - 顶部加 tab 条：`<div className="auto-tabs">` 两个 `.auto-tab`（自选股 / 自选基金），`is-on` 高亮（对齐 Settings TABS 写法）
   - `tab === 'stocks'`：渲染现有自选股内容（不动）
   - `tab === 'funds'`：渲染新 `FundWatchlist` 组件
2. 新组件 `src/components/FundWatchlist.jsx`（或 pages/ 下拆分）：
   - 表格列：代码/名称 | 最新净值(日期) | 日涨跌/涨幅 | 净值估算(涨跌幅+时间) | 3月 | 6月 | 12月 | 操作(删除)
   - 添加：复用 `AddSymbolModal`（type=fund 搜索）；分组下拉沿用现有 groups 体系
   - 估算列：`+0.32%` 样式与涨跌同色；hover/点击显示 breakdown（贡献分解）+ 免责声明；估算不可用显示「—」+ 原因
   - 空态/加载骨架/错误重试：对齐现有 wl-* 样式
3. `src/lib/i18n.js`：新增 watchlist.funds* / 表头文案 / tab 文案；`watchlist.css` 或 `automations.css` 引入 tab 样式
4. 轮询：自选基金 tab 激活时 5s 轮询 `watchlist/funds`（估算分钟级变化，可 30s；建议与自选股一致 5s 或独立 15-30s）

## 五、测试计划

- 单测：`tests/test_fund_estimate.py`——策略路由（被动/行业/主动/债券/货币/黄金/QDII/FOF 各 1 例，用固定 mock 数据）、收益率计算边界（不足 3 个月）、缓存过期、估算失败降级（数据源 500 → est=null 不炸列表）
- 冒烟：`scripts/fund_watchlist_smoke.py`——真实基金（000001 华夏成长、510300 沪深300ETF联接类、医药/白酒行业基金、纯债、货币、QDII）拉估算 + 收益率，打印 breakdown
- 前端：build + 人工点检 tab 切换/表格渲染/估算展示
- 回归：`bash run_tests.sh`（39 模块）全绿；现有自选股路径不回归

## 六、实施批次

- P1 后端：fund_estimate.py 引擎 + fund_nav.py API + db 表 + 单测
- P2 前端：Watchlist tab + FundWatchlist 组件 + i18n
- P3 联调：冒烟脚本 + 前端 build + 回归

## 七、风险与说明

- iFund 为外部服务，holdings/详情不可用时降级：只用 Tushare nav + 名称路由（被动指数/货币/黄金仍可估，主动权益标「暂无法估算」）
- 盘中行业指数实时价：腾讯行业指数代码不全时，行业主题基金降级为「重仓股 + 大盘修正」，盘后可换东财/申万行业指数校准
- QDII 估算基于最近可得海外行情，需展示「估算基于最近可得行情」
- 分红/拆分日估算偏差：以 Tushare accum_nav 序列做除权对齐
