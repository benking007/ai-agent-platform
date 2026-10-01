# fin-data CHANGELOG

按 `git log --oneline -- services/fin_data`（从旧到新）整理，同类合并，每条一行。日期为该批提交的 commit 日期（东八区）。

## 2026-05 · 并入 monorepo 与前端合并

- `32966f2` 从独立仓库并入 `ai-agent-platform` monorepo 的 `services/fin_data/`（含合并提交 0c4ffc1 / 8029e79，清理过期 stock-tracker 快照）。
- `b523da2` 将 fin-data Web 前端合并进 dashboard（`apps/dashboard`），退役 fin-data 自有 `/static`；随后清理废弃 SPA 副本与多余 index_routes 模块（6c029ee）、静态目录改名 `static/reports → reports` 并支持 env 驱动挂载（bc84d6f）。
- `70c7dcf` 安全/质量/健壮性代码审查修复；`7668095` 公共 aoth 库并入 monorepo；`e234ecb` stock-tracker 物理工作树统一进 ai-agent-platform。

## 2026-06 · ASPD A股直连数据源

- `0b9ed5e`–`0636c10` ASPD week1-3：研报列表（含 em 防封基建）、研报 PDF / 全球资讯 / 分钟资金流、巨潮公告、同花顺一致预期 EPS、mootdx F10 / 实时盘口 / 逐笔成交。
- `fe84921` / `b700345` / `b456a4e` / `abc7db1` / `5056202` ASPD 批4-5：路由拆包按源分文件、mootdx 长连接保活 + 上游健康面板、PDF LRU 清扫挪后台线程、client 单元测试 9 case、`/sources` 静态能力清单端点。

## 2026-06 · composite 综述层（dossier 家族）

- `436d22c` Phase 1 composite/{stock,market}-dossier 综述类一站式端点。
- `8d556c2` Phase 2 composite/{industry,commodity}-dossier。
- `a65c2f8` Phase 3 composite/{hk-stock,us-stock,fund}-dossier + in-flight 去重。
- `c1ad5f6` / `fb16399` composite/market-strategy 市场策略综述（含多池共振池）、composite/stock-signals 单股多策略信号雷达。

## 2026-06 · data_mirror 日线镜像层

- `4bb5c01` Phase A 日线级 read-through 镜像（data_mirror）。
- `8fb3a2a` Phase B 扩展 adj_factor + 21:00 全市场增量 cron。
- `8b43d85` Phase C 扩展 us_daily + fund_nav + 历史回填 CLI。
- `b7e7738` Phase D 扩展季度财务 + 申万行业 = 10 张表全套；`9438f5f` 元数据 LRU+TTL cache 收尾（fund-dossier 提速 5x）。

## 2026-06 · 数据修复与稳健性

- `818914d` 红K线统计 5 周静默产出错误数据 3 件套修复；`9f43aa2` backfill_daily_kline 一次性回填 5/1-6/4 并清重算。
- `8b0800b` xuangubao_pool 抓取失败率 25% → chunked upsert + ping reconnect；`240eda9` yp_topic_stocks 防御性 chunked upsert + 删废表。
- `9395983` /flow/hsgt/list 修参数名 type→hs_type，不再静默返回 0 行。

## 2026-07 · 清理

- `6aadfd9` 下线从未运行的 ash-daily subagent（无调度注册）。

## 2026-08-18 · OnePage 2.0

- `eefe870` 个股 OnePage 2.0 全量模块（五维评分/五卡/直连 LLM/缓存/二期功能）。
- `909c05e` onepage 挂载与数据层迁移（tushare_fina 路由 / holder_number / 对账字段）。

## 2026-08-19 · 单库合并与基础能力

- `9b8b9a2` / `53e1ce5` 6 库合并为单一 fin-data（表加前缀），记录最终单库状态。
- `28bba12`–`6bca492` 数据读取/写入切新库（crawl 双写 + 停 crontab 通道、sources/题材/情绪 API 新表优先+回退、红K kline_stats 新表承接、题材写回/health 切新表、旧表写入开关 `FIN_DATA_LEGACY_WRITE`）。
- `8c2b0f7`–`8eee2cc` Phase1 迁移：core/market schema 建表、symbol 归一工具、标的/日历小表迁移、大表幂等对账 + 港美标的字典补全。
- `beb72fa` / `f8c9b17` Phase2 迁移：fundamental/flow schema 建表 + 行业分类填充、fina_indicator 三合一 + 资金流/题材/情绪收敛。
- `876f58d`–`a10bf97` Phase3：text/ops schema 建表 + 快讯/舆情迁移、任务引擎（ops.jobs + worker + `/api/v1/jobs`）、质量巡检+自动补全+告警 + dashboard 任务页。
- `8439d07` 增量管道优化（批量拉取+限频+进度+断点）；`06e2b76` 调度时间调整（incremental 15:10/16:40/22:10 三时段，quality 23:30）。
- `19b47b3` / `72e47c9` ASPD 持久化 P0（一致预期+研报入库）与 P1（公告+F10 入库）；`a92415c` ASPD cron 加 --limit 切片 + misfire 宽限。
- `a0d62db` 红K统计改为 T 日 15:30 UTC+8 跑批，date 强制为 T 日；`4eab44b` 红K链路修复（读新库 daily_kline + 重算 + 调度顺序）。
- `2e62e51` 新增问财宏观自然语言查询端点。
- `f7f7813` 持仓/敏感文件移出版本库并补 .gitignore；`c5907d9` Tushare 直连加载 .env token 修复。

## 2026-08-20 · 贵金属/债券文档与看板起步

- `179f9cc` 贵金属看板二期：gold-market-extra 聚合（ETF 持仓/DXY/上期所仓单）+ 前端资金持仓卡 + 主力动态化与快讯降噪。
- `8193032` 贵金属数据治理：GLD/SLV/DXY/仓单/CFTC 持久化 MySQL（gold_pm_daily_snapshot + gold_etf_holdings_history，crawl 每日采集 + 端点读库优先）。
- `1945fc5` 债券看板 MVP：bond-overview/bond-curve/bond-spreads 三端点 + 债券板块页。
- `cd6a232` 债券看板阶段二数据类：DR007 资金面、HYG/LQD 限频重试、前端资金面与流动性卡。
- `cd64931` 债券看板阶段三数据治理：bond_daily_snapshot 表 + 采集 cron(8:40) + 读库优先 + 新鲜度巡检(9:30) + 晨报读库增强。
- `e645530` / `29b3558` 贵金属数据专题文档（GOLD_PM）+ 数据字典填充与单库决策记录。

## 2026-08-21 · 贵金属/债券看板深化

- 贵金属：`8c39fb1` 快讯情绪打分+异动归因、COT 周历史表恢复分位/周变、ETF 持仓 90 日曲线；`8d57d21` 交叉比价（金铂/金铜/金油+矿业指数，国内口径回退）、每日晨报（钉钉推送+cron）、情绪词表增强；`d2211ee` / `3b5a420` 资金持仓卡点击切换走势、比价卡/沪金主力卡尾部数据解读；`bfe3de9` gold-extra-history 增 gsr/xau/xag/tips/cftc 五 metric、gold-cot-history 周持仓、gold-snapshot 快照明细；`b5c9cf7` 核心日频指标落库（gsr/金价/银价/TIPS 回填 933 行）、gold-context 读库分位（热路径 16ms）；`1eeb882` gold-context 慢响应/失败回退 stale 缓存 + gather 总超时护栏；`41b82ae` yfinance 全局节流+429 退避；`49d1679` / `28d2c80` / `5ec30c0` 金矿背离指数 / gold-miner-spread / gold-cross-ratios 空数据修复（yfinance 重试 + 腾讯现价兜底 + 6h 缓存）。
- 债券：`8118a55` bond_curve_daily（美债 3 年回填 765 行）+bond_etf_daily 表、采集三表同写、读库改造；`1f68c1b` bond-macro-ext 聚合端点（工业增加值/社零/固投/M1/新增贷款）、10Y-PPI/CPI 实际利率、债汇联动、宏观数据日历卡；`a0aa894` 中债官网官方源接入（10Y=1.6839 口径）、bond-credit-curve 信用债端点（中票 AAA 利差 39.9bp）；`652a3e1` 单源指标合理性检查（10Y 中债 >15bp / DR007 >50bp 日变动告警）；`1b38275` bond_curve_credit 长表（5 品种全期限回填 1920 行）、快照/曲线统一官网到期口径；`d9a1baa` 债券 API 库优先改造 + credit-spread-history/macro-history/etf-history 三历史端点；`c5d45e9` / `ce58147` / `83bb522` bond-summary 数据形势总结（8 块规则生成 → 11 块全覆盖）+ BOND_PM 文档。
- 宏观：`cf3001b` 宏观分析看板 MVP（us/cn_macro_monthly 落库、FRED 采集器+cron、5 端点）；`73829d6` 阶段2（财政/房地产/外部/金融条件/领先 5 模块、FRED ID 校正、金融条件热力图+曲线倒挂监控）；`815a21c` 阶段3 AI化（5维分位评分+美林时钟定位、macro-attribution 异动归因、每日宏观简报 crawl_macro_brief）；`74153df` 领先模块补全（中国官方 PMI + 美国 ISM + OECD CLI 放弃如实 note）；`5b248ce` 宏观类端点补齐（macro-series/indicators/freshness）。
- `261290b` / `135c5e4` realtime_quote_cache DB 缓存层（Yahoo→腾讯→DB 三级降级）、债券 ETF/USDCNY/DXY 降级链路。
- `4b5111a` / `86ceba9` / `87872a1` / `174eeb1` / `2ade35b` / `887eff3` DATA_DICTIONARY（97 表）、GOLD_PM / BOND_PM 文档持续更新。

## 2026-08-22 · 基金市场与 A股市场看板

- `d593d3e` 基金市场看板 MVP：5 端点（overview/types/performance/etf/flows）ifund SQLite 只读直连 + tushare 补缺，预聚合快照落库（fund_market_snapshot）+ cron 08:42 预热。
- `860ea12` 基金市场看板假死根治：5 端点同步聚合改 asyncio.to_thread 线程池。
- `0c61110` 基金市场看板阶段2：companies/holdings/style/managers/report 5 端点 + 前端 5 tab。
- `ae60d3e` 基金市场看板阶段3 AI化：ai-themes/ai-herding/daily-brief 3 端点 + AI 洞察组 3 tab。
- `aedb13b` / `fb59732` AI 选基（规则 NLU+DeepSeek 解析→硬筛→多因子打分）与反馈闭环（ai_pick_feedback 表 + like/dislike/reshuffle）。
- `b8796a8` A股市场看板 MVP：6 端点 + 3 表 + crawl 工作日 16:30（cron 42）+ 前端 A股分类 6 tab。
- `b34763d` A股市场看板阶段2：个股筛选/龙虎榜深度/估值风险/供需行动/智能洞察 5 端点 + 11 tab。
- `c06364f` A股市场看板阶段3 AI化：智能日报/涨停复盘/轮动地图/情绪周期，15 tab。
- `bfc4ed0` / `0bb15f9` dashboard 交互：基金名称点击弹出 ifund 详情、股票名称点击→确认弹窗→onepage 自动填码。

## 2026-08-23 · XTick 接入（工作区未提交）

> 以下改动**尚未 commit**（`git status` 显示 untracked / modified），基于文件现状概括，未列出 commit hash。

- 新增 XTick 客户端 `clients/xtick_client.py` 与采集脚本 `crawl/crawl_xtick.py`（任务：news / limitboard / emotion / auction / minute1m / moneyflow / amount / shareholdercount / topholder / topflowholder / sharecapital）。
- 新增实时读穿路由 `routes/xtick_routes.py`（`/api/v1/xtick/*` 共 9 端点：deep / quote / kline-1m / amount / fundamental / minute-rt / kline-market / history / indicator）。
- 新增迁移 `migrations/20260823_xtick_high_freq.sql` / `_amount_stat.sql` / `_fundamental.sql`（5 表 + 复用 flow_money_flow；白银档无 hot/core 权限，如实标注）。
- `cron/cron_store.py` 注册 XTick 系列任务（id 43–50）；47（1m K 落库）/ 49（成交统计）/ 50（股东股本周增量）已启用，45/46/48 因白银档无权限停用。
- 聚合层增强：`composite_routes/stock_dossier.py` 增 shareholders（股东户数/十大股东/十大流通/股本，读 xtick/fundamental）；`market_dossier.py` 增 breadth（全市场成交额/涨跌家数，读 xtick/amount）；`hk_stock_dossier.py` quote_5d 增 XTick kline-market 兜底（Tushare hk_daily 限频时自动降级）。

## 2026-08-25 · cn-economy-flow 整合（工作区未提交）

- 整合 GitHub 开源项目 cn-economy-flow（中国经济资金流动全景图）进宏观板块：`data/economy_flow/economy_flow_data.json`（17 节点/41 资金流边/2 政策指令/5 主体解读报告 + 居民痛感 + 耐心资本，2025 年度公开统计快照）。
- 新增 `composite_routes/macro_economy_flow.py`：`GET /api/v1/composite/macro-economy-flow`（无参=全量，`?subject=<id>`=单主体流入/流出/解读），30min 缓存，只读静态 JSON。
- dashboard 宏观分类新增「资金流动全景」页：React 应用构建产物部署至 `apps/dashboard/static/findata/economy_flow/`，`static/index.html` 加 iframe section，`new_app.js` 加导航项。
- 更新 skill `fin-data-macro-dashboard`（资金流动全景图端点章节 + 典型问法 + 口径注意）。

## 2026-08-25 · 资金流全景图：年度切片自动化（工作区未提交）

- 新增 `scripts/build_economy_flow_year.py`：年度切片生成脚本——A 类字段（M2/社融/GDP/10Y/汇率，tushare cn_m/cn_sf + cn_macro_monthly）自动快照并打 key；B/C/D 人工字段沿用模板；目标切片已存在默认跳过（防覆盖）。
- cron `economy_flow_year_snapshot`（id 54）：每年 1 月 5 日 09:00 生成上一年切片骨架。
- 端点 `macro-economy-flow` 全量响应新增 `availableYears`；新增 `macro-economy-flow/compare?from_year=&to_year=`（资金流金额 + 节点 stats 跨年对比）。
- 前端 React 应用改造：数据改从 fin-data API 拉取（/api/findata 反代），新增年度切换器，API 不可用时回退内置 2025 快照；重新构建部署至 dashboard。

## 2026-08-25 · 资金流全景图：compare 前端视图 + B 类字段接财政部

- 前端：新增「跨年对比」页（ComparePage，Sidebar 第三导航），调用 /compare 端点展示资金流金额变化与指标变化，年份下拉自动读取 availableYears；源码纳入 apps/dashboard/static/findata/economy_flow_src/（避免再丢失）。
- B 类字段接入财政部官网数据：新增 crawl/crawl_mof_fiscal.py（列表页定位年度收支页 → 双通道抓取：直连重试 + r.jina.ai 回退 → 正则解析 → 落盘 data/economy_flow/mof_fiscal_<year>.json）；build_economy_flow_year.py 增 _mof_fiscal 取值器（一般公共预算收入/支出、税收收入、土地出让收入），打 key=fiscal_revenue/fiscal_expense/fiscal_tax/land_sale。
- cron：mof_fiscal_yearly（id 55，每年 2 月 1 日 09:30 爬财政部年度收支）。
- 2025.json：4 个 B 类字段已由人工值核对为财政部官方口径并打 key（税收收入补充官方同比 +0.8%）。

## 2026-08-25 · 资金流全景图：B 类字段补齐（外储/顺差/保费）

- 新增 crawl/crawl_annual_macro.py：外储（外管局 SAFE 新闻稿）、贸易顺差（海关年度发布会 gov.cn 转载）、保费（金融监管总局数据转载）年度数据爬取，r.jina.ai 抓取 + 正则解析，落盘 data/economy_flow/annual_macro_<year>.json；3/3 命中（33579 亿美元 / 8.51 万亿 / 6.12 万亿+7.43%）。
- build_economy_flow_year.py 增 _annual_macro：external.外汇储备/货物贸易顺差、insurance.原保险保费收入自动更新打 key（fx_reserve/trade_surplus/insurance_premium）。
- cron：annual_macro_yearly（id 56，每年 2 月 1 日 10:00 爬取）。
- 2025.json：3 个字段核对官方口径打 key，数值零污染（保费文本补年份统一格式）。

## 2026-08-25 · 资金流全景图：B 类剩余缺口（险资配置）接入

- 新增 crawl/crawl_insurance_assets.py：险资配置年度数据爬取（金融监管总局披露，经济日报 ce.cn 转载；nfra 官网为 SPA 不可直接抓）。命中：资金运用余额 38.5 万亿(+15.7%)、债券 18.7 万亿(50.4%)、股票+基金 5.7 万亿(15.4%，股票 3.73/基金 1.97)，落盘 insurance_assets_2025.json。
- build 脚本增 _insurance_assets：资金运用余额/债券配置/股票+基金配置自动更新打 key（insurance_balance/insurance_bond/insurance_equity）。
- cron：insurance_assets_yearly（id 57，每年 3 月 1 日 10:30）。
- 2025.json：债券 19.4→18.7 万亿、股票基金 5.9→5.7 万亿（对齐官方精确口径）；存款配置 8.2% 无官方源留人工。

## 2026-10 · 产品主数据文档

- 任务、cron、生产开关以 `docs/runbooks/product-master.md` 为准。ADR 0001–0005 与各 runbook 对齐到当时已经合并的代码：港交所列表、Nasdaq `ETF=Y`、`ARC`→NYSEARCA、HKEX 表头首行与 dimension 重读。
- 2026-10-01 验收后生产上 `event_us_basic`、`event_us_etf`、`event_hk_etf_index` 为 `active + enabled=1`。seed 对新行仍是 `registered + enabled=0`，不覆盖已打开的行。
