# run 864（task 76 金银快讯）复盘与优化方案

- 日期：2026-09-06
- 运行：task 76「第一手关于金银的快讯」，manual 触发，08:19:46 → 08:21:07（约 80s），run 记录 status=success
- 工作区：`data/workspaces/15/automation/76/864/`
- 关联文档：`docs/automation-creator-optimization-requirements.md`（creator/任务创建侧需求书，本文件为执行侧配套）

---

## 1. 起因

### 1.1 任务背景

task 76 是「第一手关于金银的快讯」自动任务：期望在每天 08:20 左右（manual 本次）拉取当日黄金/白银的第一手新闻快讯，产出晨报式摘要。任务契约的 required_dimensions 覆盖：金银行情、价格趋势、波动与关键时间区间、当日驱动事件（新闻）等。

### 1.2 运行预期

- 当日（9/6 周日）应有金银相关第一手快讯可用；
- child 应能从新闻源取到当日事件，叠加行情/宏观上下文，产出可直接交付的晨报。

### 1.3 现实（本次运行前的已知风险）

- 上一轮 task 73（run 861，9/5）已出现「ths_flash 金银新闻停在 8/29、当日无新闻」症状，被归因为 ths_flash 索引停滞，尚未根因定位（当时怀疑是上游源停更）。
- 本次运行前未做 ths_flash 抓取侧检查，任务直接开跑。

---

## 2. 经过

### 2.1 时间线

| 时间 | 事件 |
|---|---|
| 09-06 08:19:46 | run 864 启动（manual），3 轮编排 × 每轮 2 child |
| 08:19:14 | child 首批 fin_data_query 返回（gold-news-sentiment 等） |
| ~08:20:39（UTC 00:20:39） | round_03 两 child 报 `token budget exhausted before child dispatch`（未派发即失败） |
| 08:21:07 | 运行结束，finalize 走 harness_llm（非 emergency），status=success |
| 产物 | `final/report.md` 金银市场晨报（带"新鲜度降级"横幅） |

### 2.2 三轮编排与子任务结果

| 轮次 | child | 工具调用 | 结果 | 错误 |
|---|---|---|---|---|
| round_01 | child_01 | ~15 次（data_index_search ×2、fin_data_catalog ×1、fin_data_query ×12） | partial | `MAX_ITER_INCOMPLETE`（轮次耗尽未产出合法 result.json） |
| round_01 | child_02 | 8 次（catalog + gold-news-sentiment/gold-context/aspd global 等） | partial | 无（正确写"当日无直接金银快讯"，给出间接地缘催化） |
| round_02 | child_01 | - | partial | `MAX_ITER_INCOMPLETE` |
| round_02 | child_02 | - | partial | `MAX_ITER_INCOMPLETE` |
| round_03 | child_01 | 无 | **failed** | `token budget exhausted before child dispatch` |
| round_03 | child_02 | 无 | **failed** | `token budget exhausted before child dispatch` |

- round_03 gate：pass=False、usable=False、action=retry；最终由 finalization 以 `finalize_partial + harness_llm` 收尾，errors=[]，未走 emergency 模板。
- token：总 usage input 485,098（cached 324,608）、output 16,862；budget actual input 322,794。

### 2.3 数据获取面（本次核心观察）

**成功（行情/宏观/上下文，全部 success:true 且数据可用）**

| 数据 | 内容 | 口径 |
|---|---|---|
| commodity-dossier | 伦敦金 4430.96（-0.94%）、伦敦银 66.17（-1.18%）、518880 ETF 9.164、铂钯 | 9/5 收盘 |
| gold-context | 金银比 66.96（17% 分位，正常区）、金价 3 年 85.2% 分位 HIGH、TIPS 10y 2.45%（99.1% 分位）、CFTC | TIPS 为 9/2 口径 |
| db 快照 | DXY 99.04（9/3）、SHFE au_wh（9/4） | 快照表滞后 1-3 天 |
| aspd/news/global | 50 条当日新闻（含美伊冲突、以军、普京等） | 当日新鲜，但无金银直接条目 |

**失败（新闻/事件面）**

| 数据 | 结果 | 说明 |
|---|---|---|
| ths_flash 快讯（黄金/白银关键词） | 各 15 条，全部 8/29 旧闻 | 当日零条；上游索引停滞 |
| gold-news-sentiment（快讯情绪） | 3 次查询全空（items=0，bull/bear/neutral 全 0） | 底层无当日新闻可算，"中性"为空算结果 |
| 当日盘中实时报价 | 无 | 报告已声明"9/5 收盘口径，亚洲时段开盘后无法确认" |

### 2.4 产物质量（与 run 861 对比）

**已改善（用户已实施部分优化的效果）**
1. finalize 未走 emergency：method=harness_llm、errors=[]（run 861 曾因 synthesis reserve 耗尽走 deterministic 模板）。
2. 新鲜度语义进契约并被执行：报告开头即"新鲜度降级"横幅，8/29 旧闻仅作趋势背景且标注口径，未冒充当日结论。
3. child_02 正确写"当日无直接金银快讯"，给出时间窗内的间接地缘事件（伊朗革命卫队、以军撤军等）作避险催化候选。

**仍存在的问题**：见下节。

---

## 3. 问题清单（含根因与证据）

### P1 上游 ths_flash 抓取死亡（9/1 起 100% 失败）——本次"当日无新闻"的直接原因

**现象**：ths_flash 索引停在 8/29~8/30，9/6 搜索"黄金/白银"只返回 8/29 旧闻。

**根因（已实证，见 3.1 专项诊断）**：增量爬虫 `crawl/crawl_ths_flash.py` 的状态机死锁：
- 10jqka flashnews 接口只保留约 6-7 天历史窗口（实证：seq≤679425000，即 8/31 09:00 之前，返回空列表）；
- 脚本 state（`data/ths_flash/state.json`）卡在 2026-08-19（系统 crontab 8/19 因 dual-write 被注释；APScheduler 侧 8/31 02:43 曾推到 08-30 后亦停）；
- 增量逻辑要求"从最新翻页直到遇见早于 last_crawl_date 的条目"才算成功，但接口窗口（8/31 09:00）永远够不到 8/19/8/30 → 每次运行在窗口边界失败（`Expecting value: line 1 column 1 (char 0)`，31s 后退出，9/1 起每天 144 次 failed 无告警）；
- **附带缺陷**：失败前已抓到的 480 条（9/6→8/31 09:00）未落盘即丢弃（异常分支只更新 state，不保存 daily 文件）。

**影响链**：10jqka 接口本身活着且有 9/5 数据 → crawl 死 → `data/ths_flash/*.json` 停 8/19 → 同步库停 8/29~8/30 → 搜索 API / news 工具只能返回旧闻 → run 864 child 得到"当日无"。

### P2 child 未启用已有的联网兜底（news 工具 / web_search 全开却没用）

**现象**：child 全程只用 `data_index_search → fin_data_catalog → fin_data_query` 直查目录端点（ths_flash search、gold-news-sentiment），得到空结果后写"当日无"，没有换源。

**根因**：工具面其实齐全且全开——automation_config tool_groups 全 true，child 白名单含 `news`（agent_tools.py 注册说明："source=flash 同花快讯，自动探测停滞并切换 global/网页搜索"）与 `web_search`/`web_fetch`（general_data_web 组）。但 child 系统提示词（AUTOMATION_CHILD_SYSTEM_PROMPT）引导"金融取数优先用专用工具，不足时 fin_data_catalog → fin_data_query"，把新闻也当普通数据端点走 catalog 直查，**没有把带停滞切换的 `news` 工具排在新闻类需求前，也没提示"新闻空结果可换源"**。内置 web 兜底全程未激活。

### P3 编排空转与预算耗尽（3/4 有效轮次未收尾，round_03 直接 failed）

**现象**：round_01/02 共 3 个 child `MAX_ITER_INCOMPLETE`（轮次耗尽未产出合法 result.json），round_03 两 child `token budget exhausted before child dispatch`（未派发即失败）；总 input 48.5 万接近 run 861（47.9 万）水平。

**根因**：与 run 861 同源——预算无分层硬预留（C2），child 轮次上限耗尽与父级取数互相挤占；round_03 gate 已 pass=False 仍继续 retry 派发，未提前终局（C1）。run 记录 status=success 掩盖了 round_03 全部 failed 的异常（终态语义失真，C3——本次因 finalize 走 harness_llm 且报告质量可接受，失真程度低于 run 861 的 emergency 案例，但状态语义问题仍在）。

### P4（过程性）双轨调度与状态不一致

**现象**：ths_flash 抓取存在系统 crontab（8/19 注释）与 APScheduler（cron_tasks id=1，enabled=1）双轨；APScheduler 8/31 02:43 曾把 state 推到 08-30，但文件 `state.json` 仍显示 08-19（两份 state/写入路径不一致）。

**影响**：排查时状态对不上，且 crontab 注释/APScheduler 存活的错位让"谁在抓"无法一眼确认。

---

## 3.1 专项诊断：ths_flash 抓取死亡（2026-09-06 人工实测）

1. 直连 10jqka API：HTTP 200，正常返回（9/5 22:12 最新，seq 679628506），接口活着。
2. 脚本 `crawl_ths_flash.py --no-verify-ssl`：31.7s 后失败 `Expecting value`，与 APScheduler 每次 failed 的耗时（~31s）吻合。
3. patch 逐页打印：24 页（480 条，9/6→8/31 09:00）全部成功，第 25 页（8/31 09:00 前）响应不可解析。
4. 采样历史 seq：seq=679435752（8/31 10:05）正常；**seq≤679425000（8/31 09:00 前）全部返回空列表**。
5. 结论：接口历史窗口 ≈ 最近 6-7 天，截止 8/31 09:00；state 卡在窗口外 → 增量死锁；窗口外历史（8/19-8/31）接口已取不回，需换源补或接受缺失。

---

## 4. 优化方案

按优先级分三批。每条含：问题、方案、改动点、验收。

### P0（立即，1-2 天）——恢复数据 + 修状态机

**O1. 重置 ths_flash 抓取 state，恢复当日抓取**
- 方案：把 `data/ths_flash/state.json` 的 last_crawl_date 重置为窗口内日期（如 2026-08-31 或清空走 init），并统一 APScheduler 侧 state 与文件 state（消除双轨不一致）。
- 改动点：state.json 一行；核对 cron_store 的 cwd/state 落点，使 APScheduler 与人工跑写同一份 state。
- 验收：下个调度周期 cron_logs success；`data/ths_flash/<当日>.json` 出现当日数据；搜索 API 能搜到当日新闻。

**O2. 修 crawl 状态机：失败/空页容忍 + 先落盘后推进**
- 方案：增量翻页遇空列表或解析失败时，若已连续覆盖"最新往前 ≥3 天"，则视为部分成功：保存已抓 daily 文件、把 state 推进到实际覆盖的最大日期、正常退出（0）；抓到的页先写盘再继续翻页，任何异常路径不丢已抓数据。
- 改动点：`crawl/crawl_ths_flash.py`（crawl() 循环与异常分支）。
- 验收：人工跑一次返回 0 且当天数据落盘；再跑一次只抓增量不重复；state 停在窗口内。

**O3. 停滞告警（对齐需求书 D2）**
- 方案：APScheduler/cron_logs 侧加健康探针：同一 source 连续 N 次 failed（或 last_success 超过 X 小时）即告警（通知渠道对齐 D3），并让搜索 API 对停滞源自动回退。
- 改动点：fin-data health_probe / cron_logs 检查 + 告警。
- 验收：人为停源后 N 分钟内收到告警。

### P1（1 周内）——child 工具路由与换源

**O4. 新闻/资讯类双源硬约束：内部源优先 + web 搜索必须（对齐需求书 F1；automation 与 chat 同口径）**
- 方案：对所有资讯/快讯/新闻/消息类取数（automation child 与 chat executor 一致）：
  ① 先查内部新闻源（ths_flash / aspd 7×24 等 fin-data 源）；
  ② **无论内部源是否有结果，都必须再执行一次 web_search 补充当日外部新闻**（用户 2026-09-06 确立的硬约束，非可选项）；
  ③ 双源结果都入报告并标注来源与口径；内部源停滞/为空时，web 搜索是唯一事实来源，禁止仅凭内部源空结果写"当日无"收尾；
  ④ 工具路由：新闻类需求优先用 `news` 工具（自带停滞探测与网页切换），不足时 catalog 直查 + `web_search` 兜底（把 chat 侧 EXECUTOR 的"先换源"阶梯升级为强制项并搬入 automation_child）。
- 改动点：`app/agent_prompts.py`（AUTOMATION_CHILD_SYSTEM_PROMPT 与 chat executor prompt）、gate 新闻维度 web 证据校验（automation_policy）。
- 验收：重跑 task 76 克隆：ths_flash 停更场景下 child **至少一次 web_search**，报告含当日外部新闻来源（非空"当日无"）；chat 侧资讯问答同口径满足。

**O5. news 端点服务端回退（更根治，agent 无感）**
- 方案：`news(source=flash)` 与搜索 API 的 ths_flash 路径：当源索引停滞（最新日期 < 当日）时自动探测并切换 global / 网页搜索，复用现有 `_news_web_fallback` 逻辑。
- 改动点：`app/agent_tools.py`（news 工具停滞探测升级）、fin-data 搜索路由。
- 验收：模拟停滞，`news(source=flash, q=黄金)` 返回当日外部新闻并标注来源切换。

### P2（与需求书同步的编排预算治理）

**O6. 预算分层硬预留 + gate 提前终局（对齐需求书 C1/C2/C3）**
- 方案：父级 orchestration 与 child 轮次预算分层预留；round_02 后 gate 若 pass=False 且无 retryable 缺口则直接 finalize_partial，不空转 round_03；run 终态语义上浮：round_03 failed 时 run 状态不写 success（或写 partial 并附说明）。
- 改动点：automation_runner / orchestrator 预算与终态逻辑。
- 验收：重跑克隆：无"token budget exhausted before child dispatch"；无 gate retry 空转；run 状态如实反映 partial。

**O7. child 收尾机制（新增条目）**
- 方案：child 轮次耗尽（MAX_ITER）时也应产出结构化收尾 JSON（把已固化的 facts/gaps 写入 result.json），而不是只留"轮次耗尽已保留材料"摘要。
- 改动点：child executor 的迭代上限分支。
- 验收：重跑克隆：不再出现 MAX_ITER_INCOMPLETE 且材料全丢；partial 结果可被 gate 消费。

---

## 5. 与既有需求书的关系

本文件与 `automation-creator-optimization-requirements.md` 互补：

| 本文件条目 | 需求书条目 | 关系 |
|---|---|---|
| P1/O1/O2/O3 | D2（数据源备用/停滞告警）、D1（新鲜度校验） | 执行侧落地；需求书只定义语义 |
| P2/O4/O5 | F1（新闻双源硬约束，用户 2026-09-06 确立）、D2 | O4 已升级为 F1 约束（automation+chat 同口径）；需求书新增 F 系列 |
| P3/O6 | C1（gate 提前终局）、C2（预算分层硬预留）、C3（终态语义上浮） | 一致，O6 为 run 864 克隆验收 |
| P3/O7 | （新增）child 收尾健壮性 | 建议同步补入需求书 |

## 6. 数据源结论（供排期参考）

- ths_flash 10jqka 接口：健康，但**只保留近 6-7 天**；窗口外历史不可回溯，8/19-8/31 缺口需换源（aspd 7×24、新浪 7x24 等）补或接受缺失。
- 金银"第一手快讯"的当日可得性依赖抓取恢复（O1/O2）+ 换源兜底（O4/O5）双保险；单一依赖 ths_flash 的自动化任务在源停滞期间必然"当日无"。
