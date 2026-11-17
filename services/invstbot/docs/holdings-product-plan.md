# 我的持仓（Holdings）需求文档 v2 — 可落地版

> 基于需求粗稿 + 架构调研 + 2026-09-09 用户拍板决策（§2 决策记录）综合而成。
> 本稿在 v1 基础上修订：积存金改 AU T+D 报价、多币种原币展示+总人民币汇总、截图 vision 录入为默认入口、行情 1s 轮询。

## 1. 定位与范围（MVP）

- 入口：myfund-web 左侧边栏「用户菜单左侧」新增「我的持仓」（Sidebar.jsx:741 用户区插入图标入口）。
- 三类资产：股票（A/H/美）、基金（场内 ETF/LOF + 场外）、黄金（积存金 + 实物金 AU9999）。
- 核心闭环：**截图/手动录入持仓 → 行情/净值自动刷新 → 市值/收益/今日收益计算 → 分币种汇总**。
- 录入双通道：默认「上传截图 + vision 识图 + 用户确认」；支持纯手工录入（默认填市值+收益反推成本，可补细节）。
- MVP 不含：持仓分析诊断、调仓建议、自动同步券商、多账户聚合、已实现收益拆分、年化收益（buy_date 留口后续可算）。

## 2. 决策记录（用户已拍板）

| # | 决策 | 落地方案 |
|---|---|---|
| 1 | 积存金报价用 **AU T+D** 报价 | 估值价 = `/api/v1/realtime/precious-metals` 的 `gds_AUTD`（黄金价格网，免 key，盘中实时）；页面标注「参考价：上金所 AU(T+D)」；与实物金（AU9999 实时价）分开取价 |
| 2 | 原币展示，总资产分 **美元/港币/人民币** 分项汇总 + 一个**总人民币** | 前端总览卡按 currency 分组汇总；总人民币 = CNY + USD×USDCNY + HKD×HKDCNY（汇率走新增 `/api/holdings/fx`，实时 qt 短格式，降级 fx_daily 日线） |
| 3 | 与策略平台 portfolio **完全独立** | 不互相读写；表结构无关联约束 |
| 4 | 默认录入：**截图 + vision 识图**（经用户确认）；手工录入默认**市值+收益**（反推成本），可补充细节 | 新增 `POST /api/holdings/ocr`；前端确认表单；手工表单默认字段=市值、持仓收益，成本=市值−收益，数量/成本价/日期/费用为补充项 |
| 5 | 股票、黄金行情 **1s 轮询** | 照抄 Watchlist 1s 批价（≤80 只）+ 60s 兜底补字段 |
| 6 | 入口位置 | 仅用户菜单左侧图标（不占业务导航） |

## 3. 系统现状与落点映射

| 层面 | 现有可复用 | 需新增 |
|---|---|---|
| 数据表 | 双引擎同构 DDL + init_db 自动建表（schema_mysql.py / schema_sqlite.py / db.py:674） | holdings、holding_transactions |
| 代码识别/联想 | `asset_identity` resolver（识别+歧义 409）；watchlist `_catalog_matches/_catalog_lookup` | 无 |
| 股票行情 | `quotes.fetch_realtime_map`（腾讯 qt 三市场，quotes.py:163） | 无 |
| 基金净值 | `fund_nav.fetch_live_nav_snapshot`（iFund :8003，fund_nav.py:120） | 无 |
| 黄金 | fin-data `/api/v1/realtime/sge`（AU9999，东财 push2）与 `/api/v1/realtime/precious-metals`（gds_AUTD） | 无 |
| 汇率 | qt 短格式 `whUSDCNY` 已解析未暴露（realtime_quotes.py:174） | 薄封装 `/holdings/fx`；降级 fx_daily |
| **截图识图** | uploads 模块（classify/save_bytes，uploads.py）；model_routing `vision_model_key`（deepseek-v4-flash-vision-exp）；chat.py image_paths → vision LLM 调用先例 | `POST /api/holdings/ocr` + OCR prompt |
| 路由/认证 | get_current_user（JWT dict）、get_conn()、`with get_conn() as conn`、占位符 `?`、HTTPException | app/holdings.py |
| 前端 | AddSymbolModal（代码联想）、ConfirmDialog、tokens 红涨绿跌、FormData 上传先例（client.js:402/868）、Watchlist 1s 轮询 | Positions.jsx/positions.css、positionsApi、i18n positions.* |

## 4. 关键架构决策

- **不新建行情缓存表**：复用 quote_cache / fund_nav_cache / gold_close_cache；持仓收益实时拉行情计算。
- **数量/金额文本存 Decimal 算**（项目惯例）：quantity/cost_price/cost_amount 存十进制字符串。
- **积存金估值**：统一 AU(T+D) 价（用户决策），误差来源=银行挂牌点差，页面免责声明。
- **多币种**：持仓表 currency 字段（CNY/USD/HKD）；行情原币展示；汇总按决策 2 折算。汇率取实时 qt 短格式（需 fin-data 加薄端点），失败降级 fx_daily 日线（GMT 滞后 1 天需标注数据时间）。
- **OCR 识图**：复用 chat 的 vision 链路（uploads 存图 + model_routing vision key + image_paths 传图），新增独立端点与结构化 prompt；**识别结果一律经用户确认后才落库**，识别失败降级手动录入。

## 5. 数据模型

### 5.1 holdings（持仓主表）

```sql
-- MySQL（加入 schema_mysql.py 的 MYSQL_SCHEMA + MYSQL_TABLES；SQLite 对应同构）
CREATE TABLE IF NOT EXISTS holdings (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    asset_type VARCHAR(16) NOT NULL CHECK (asset_type IN ('stock','hk','us','fund','gold')),
    gold_sub_type VARCHAR(16) NULL CHECK (gold_sub_type IN ('accumulated','physical')),
    symbol VARCHAR(64) NOT NULL,              -- 股票/基金代码；黄金: 'AU9999' 或银行代码
    name VARCHAR(512) NOT NULL DEFAULT '',
    market VARCHAR(8) NOT NULL DEFAULT 'CN',  -- CN/HK/US/OFC/SGE...
    currency VARCHAR(8) NOT NULL DEFAULT 'CNY',
    quantity VARCHAR(80) NOT NULL,            -- 股/份/克（Decimal 字符串）
    cost_price VARCHAR(80) NULL,              -- 成本价/净值/克价
    cost_amount VARCHAR(80) NULL,             -- 成本金额
    bank_code VARCHAR(32) NULL,               -- 积存金银行代码
    buy_date VARCHAR(10) NULL,                -- YYYY-MM-DD
    account VARCHAR(128) NULL,                -- 券商/平台/账户
    note VARCHAR(512) NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'active' CHECK (status IN ('active','archived')),
    created_at {TS}, updated_at {TS},
    PRIMARY KEY (id),
    KEY idx_holdings_user (user_id, asset_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
-- SQLite：id INTEGER PRIMARY KEY AUTOINCREMENT；user_id INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE；
-- 时间 TEXT DEFAULT (datetime('now'))。
```

- 唯一性业务层校验（MySQL 含 NULL 唯一键不判等）：插入前查重，冲突 409。
- 录入口径（决策 4）：手工默认「市值+收益」→ cost_amount = 市值 − 收益，cost_price = cost_amount / quantity（quantity 未填则不展示成本价）；用户补 quantity/cost_price 后以补充项为准。

### 5.2 holding_transactions（交易流水）

```sql
CREATE TABLE IF NOT EXISTS holding_transactions (
    id BIGINT NOT NULL AUTO_INCREMENT,
    holding_id BIGINT NOT NULL,
    trade_date VARCHAR(10) NOT NULL,
    type VARCHAR(16) NOT NULL CHECK (type IN ('buy','sell','dividend','split','fee')),
    quantity VARCHAR(80) NULL,
    price VARCHAR(80) NULL,
    fee VARCHAR(80) NOT NULL DEFAULT '0',
    note VARCHAR(512) NULL,
    created_at {TS},
    PRIMARY KEY (id),
    KEY idx_txn_holding (holding_id),
    CONSTRAINT fk_txn_holding FOREIGN KEY (holding_id) REFERENCES holdings(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

- 存在流水：成本=加权平均（Σ(qty×price)+Σfee）/Σqty，服务端重算回写 cost_price/cost_amount；手动再改成本 → 轻提示确认。

## 6. 数据源矩阵

| 资产 | 数据源 | 端点/函数 | 延迟 | 降级 |
|---|---|---|---|---|
| A/H/美股票实时 | 腾讯 qt | `/api/v1/realtime/quotes`（sh600519/hk00700/usAAPL，≤100 只/次） | 秒级，前端 1s 轮询 | web/quote（Google+Yahoo） |
| 股票昨收/涨跌 | qt 报价自带昨收 | — | — | — |
| 场内基金/ETF | Tushare | `tushare/etf/daily` 等 | T+1 | — |
| 场外基金净值 | iFund :8003（东财主源三源轮换） | `fund_nav.fetch_live_nav_snapshot` | T+1（当日 20-23 点） | tushare/fund/nav |
| 实物金 AU9999 | 东财 push2（免 key） | `/api/v1/realtime/sge?products=AU9999` | 秒级（15s TTL） | 黄金价格网回退 |
| **积存金估值（决策 1）** | 黄金价格网 | `/api/v1/realtime/precious-metals` → `gds_AUTD` | 盘中实时 | 与 AU9999 同降级 |
| 汇率 USDCNY/HKDCNY | 腾讯 qt 短格式 | 新增薄端点（whUSDCNY，HKDCNY 缺则 USD 交叉） | 秒级 | fx_daily 日线（GMT 滞后 1 天，标注） |
| AU9999 日线 | Tushare sge_daily | `/api/v1/tushare/spot/gold/daily` | T+1 | 需 2000 积分；无则用实时端点 |

## 7. 后端 API 设计（app/holdings.py，前缀 /api/holdings）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | /ocr | **截图识图**：multipart 图片 → uploads.save_bytes → vision 模型（model_routing vision key）→ 结构化 JSON（行数组：asset_type/symbol/name/quantity/market_value/profit/currency/bank_code）→ 返回 `{items:[...]}` 供前端确认表单预填；解析失败 422 提示手动录入 |
| GET | /holdings | 列表（不含行情）`{items:[...]}` |
| POST | /holdings | 批量/单条保存（OCR 确认表单提交）；asset_identity 校验、查重 409、二选一成本口径（§5.1） |
| PUT | /holdings/{id} | 编辑（quantity/cost/buy_date/account/note） |
| DELETE | /holdings/{id} | 删除（前端 ConfirmDialog 二次确认） |
| GET | /quotes | 批量行情快照：股票 fetch_realtime_map、基金 fetch_live_nav_snapshot、黄金 sge/AUTD；统一 shape `{symbol:{price,prev_close,change_pct,quote_time,source}}` |
| GET | /fx | 汇率：`{USDCNY, HKDCNY, ts, source}`（qt 短格式实时，降级 fx_daily 并带 source 标记） |
| GET | /{id}/transactions | 流水列表 |
| POST | /{id}/transactions | 加流水 → 重算加权成本回写 |
| DELETE | /{id}/transactions/{txn_id} | 删流水 → 重算 |

- 认证：全部 `user: dict = Depends(get_current_user)`，按 `user["id"]` 隔离。
- 错误：HTTPException（400 校验 / 404 / 409 重复 / 422 OCR 解析失败）。
- 汇总：前端聚合（quotes + fx + holdings 三数据源在前端计算），服务端提供公式。
- OCR prompt 要点：输出 JSON、字段限定、无法识别返回空数组+置信度、禁止编造代码。

## 8. 前端设计

### 8.1 入口与路由
- `src/pages/Positions.jsx` + `src/styles/positions.css`；App.jsx lazy（:35 后）+ `<Route path="/positions">`（:280 前）。
- 侧栏入口：Sidebar.jsx:741 用户区，头像按钮（:743）**左侧**插 `<Link to="/positions">` 图标项（rail 折叠态 64px 样式）。

### 8.2 页面结构
- **总览卡**（决策 2）：三行分币种资产小计（人民币/美元/港币）+ 一行**总人民币**（含折算汇率与数据时间戳）；今日收益同口径。行情时间戳：「行情更新于 HH:MM:SS；基金净值日期 YYYY-MM-DD；汇率更新于 HH:MM」。
- **Tab**：股票 | 基金 | 黄金；黄金内分组「积存金（AU T+D 参考价）/实物金（AU9999）」。
- **列表**：字段按粗稿 §4.2；涨跌 .pill-up/.pill-down 红涨绿跌；基金页顶部「净值每日更新」提示条；**积存金列**（已确认单列）：产品名称/持有克重/成本价·克/参考价（AU T+D）/参考市值/持仓收益/收益率，分组标注「参考价：AU(T+D)，与银行挂牌价有价差」，不展示银行买/卖双价。
- **添加入口**（右下角「+」）：弹层两通道——「上传截图识别」优先展示（拖拽/点击上传 → 识别中 loading → 确认表单逐行可编辑 → 保存）；「手工录入」折叠在下方（**必填三字段顺序已确认：代码联想 → 市值 → 持仓收益**；可展开补充数量/成本价/买入日期/费用/平台/备注）。
- 编辑弹窗：.modal-overlay/.modal-card 约定；删除用 ConfirmDialog。
- 空态：.empty-state + 引导上传/录入。

### 8.3 实时刷新（决策 5）
- 股票/黄金：**1s 批价轮询**（≤80 只，in-flight 互斥，失败保留上轮）+ 60s 补字段兜底；页面隐藏时暂停（visibilitychange 惯例）。
- 基金净值：进页拉一次 + 60s 缓存；汇率：60s 轮询 /fx。

### 8.4 i18n 与 API 客户端
- i18n.js 新增 `positions.*`（zh/en 各补，约 140 key：Tab、列、表单、OCR 流程文案、免责声明）。
- client.js 新增 `positionsApi`（list/quotes/fx/ocr/add/update/remove/transactions），照抄 watchlistApi 写法；OCR 上传用 FormData（参考 client.js:402 先例）。

## 9. 计算口径

- 市值 = quantity × 最新价（基金=最新净值；积存金=gds_AUTD；实物金=AU9999）
- 持仓收益 = 市值 − cost_amount；收益率 = 持仓收益 / cost_amount
- 今日收益 = quantity × (最新价 − 昨收)（基金无盘中估算显示「--」）
- 手工录入反推：cost_amount = 市值 − 收益
- 总人民币 = CNY + USD×USDCNY + HKD×HKDCNY（汇率缺省时该项以「--」呈现，不影响分币种展示）

## 10. 非功能需求

- 性能：首屏 ≤3s；1s 批价单请求 ≤80 只（qt 上限 100）；单体单 worker 按单机容量设计，不做并发承诺。
- 精度：价格 2 位、净值 4 位、克重 3/2 位、金额 2 位、百分比 2 位（Decimal 计算）。
- 安全：JWT；上传图片复用 uploads 白名单（扩展名+嗅探+大小限制）；OCR 结果不落库直到用户确认；免责声明（页面 footer + 首次录入提示）：「收益计算仅供参考；积存金为 AU(T+D) 参考价，与银行挂牌价有差异；实际以券商/基金公司/银行数据为准」。
- 移动端：767px 断点；表格横向滚动+隐藏次要列；上传支持拍照/相册。
- 合规：行情源全部复用既有合法数据源，无新增爬取。

## 11. 里程碑与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| M0（1-2d） | 两张表 DDL + CRUD API + 单测（DB_ENGINE=sqlite ./run_tests.sh）+ /positions 空壳与菜单入口 | 单测绿；页面可达 |
| M1（2-3d） | 股票：录入/编辑/删除 + quotes + 1s 轮询 + 分币种汇总卡（含 /fx） | 录 600519 → 1s 刷价，收益正确 |
| M2（1-2d） | 基金（iFund 净值 + 净值日期 + 「--」占位） | 场外净值正确标日期 |
| M3（1-2d） | 黄金：AU9999 实物 + AU(T+D) 积存金 + 免责标注 | 实物金收益与 AU9999 一致；积存金标注参考价 |
| M4（2-3d） | **OCR 截图录入**：上传→vision→确认表单→落库；识别失败降级手动 | 券商/基金/银行持仓截图各一例识别正确 |
| M5（1-2d） | 流水重算 + 移动端适配 + 异常态（停牌/断线/汇率缺失） | 加流水自动重算；手机端流畅 |

## 12. 验收标准

- 可添加股票、基金、积存金、实物金持仓（OCR 与手工两条通道）。
- 股票与黄金行情 1s 内刷新，市值/收益/今日收益与行情一致。
- 基金按最新净值计算并显示净值日期。
- 总览卡：分币种小计 + 总人民币（含汇率时间戳）；汇率缺失时明确「--」。
- OCR 识别结果经确认后落库，可逐行修正；识别失败有手动兜底。
- 多笔流水自动加权重算成本。
- 异常行情/汇率源不崩溃，有合理提示。
- 移动端操作流畅。

## 13. 风险清单

- 积存金以 AU(T+D) 估值与银行挂牌价有固定价差（已按用户决策接受，页面免责标注）。
- OCR 识别准确率依赖 vision 模型与截图格式：不同券商截图版式差异大 → prompt 需内置多版式容错；识别失败兜底手动。
- sge_daily 2000 积分（AU9999 日线历史；实时端点免 key 不受影响）。
- 港股日 K 上游限频（今日涨跌用 qt 实时自带昨收，不依赖）。
- HKDCNY 实时短格式待确认（缺则 USD 交叉）；fx_daily 降级滞后 1 天需标注。
- 文本存 Decimal 边界（沿用项目惯例，单测覆盖重算精度）。

## 附：调研证据索引（文件:行号）

- 后端：schema_mysql.py:32/78、schema_sqlite.py:4、db.py:512/674/65、auth.py:233、watchlist.py:18/124/141/276/342/371、quotes.py:51/163、fund_nav.py:120/166、main.py:427
- vision：uploads.py:19/73/103、model_routing.py:33/157/166、chat.py:156/466/541/1070、agent_prompts.py:460
- 数据源：agent_tools.py:496-548/1380；fin_data routes/realtime_routes.py:89/164/191、services/realtime_quotes.py:127/174、realtime_sge_em.py:244、tushare_spot_fx_routes.py:30/44/85；fund_estimate.py:1755/1788（AU9999/AUTD 变更）；ifund agent_tools_ifund_mcp.py:232
- 前端：App.jsx:35/81/280、Sidebar.jsx:146-166/741-757、AddSymbolModal.jsx:74-110、ConfirmDialog.jsx:4、Watchlist.jsx:612/644、tokens.css:60-63/192/259/341、i18n.js:8/1871/3113、client.js:100/402/441-451/868、components.css:173/184/217
