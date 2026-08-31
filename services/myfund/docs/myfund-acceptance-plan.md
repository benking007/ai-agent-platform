# myfund 验收计划 — 验收轮 A 检查清单

> ## 验收执行摘要（终态，2026-08-26）
>
> | 轮次 | 结果 | 说明 |
> |---|---|---|
> | 轮 A · 后端 | **23 PASS / 2 FAIL（已修复）/ 1 条件通过 / 3 N/A**（共 29 项） | 2 个 FAIL（M3-06 重试、M3-07 熔断）在轮 B 实现并通过验收；另有当场修复 2 处（chat 未知 job_id 404、PBKDF2 迭代 120000→260000）。详见 `myfund-acceptance-a-backend.md` |
> | 轮 A · 前端 | **7/7 PASS** | 构建/代理/路由/页面/组件/风格 token/preview 全过。详见 `myfund-acceptance-a-frontend.md` |
> | 轮 B | **10/10 PASS** | M3-06/M3-07 实现 + 边界/稳定性（B01–B10）。详见 `myfund-acceptance-b.md` |
> | 轮 C | 见 `myfund-acceptance-c.md` | **另一条线执行中，以其结果为准**（本文件为计划模板，不重复登记 C 轮明细） |
>
> 结论：M1/M2/M3 全链路非降级态（真实 agim harness + 真实 bgjob + 真实数据）；跨切面红线（限频 / fund-dossier 禁用 / 端口 8010 / fin-data 仅本机）全 PASS。遗留项见 `myfund-project.md` 第 5 节。

> 用途：验收轮 A 的执行检查单。依据 `myfund-prd.md`（第 3/4/6/10/11 章）与 `portwise-ui-visual-analysis.md`（风格 token）。
> 状态列执行时填写：`pass` / `fail` / `N/A` / `条件通过（附条件）`。
> 端口基线：任务基线为 **8010**（PRD 草案 8.3 写作 8002，若实际部署不一致，在 X-03 记录实际值并以此验收）。
> 本清单只定义验证方法与预期，不替代执行；执行时所有 curl 均在部署机本机执行。

---

## 1. 验收轮 A 范围

| 模块 | 覆盖内容（对照 PRD） | 说明 |
|---|---|---|
| M1 项目骨架与认证 | services/myfund 骨架（FastAPI + MySQL 双引擎，无 Alembic；**迁移前**草案：FastAPI + SQLite + Alembic）、JWT、注册/登录（本地 + Google OAuth）、订阅基础字段、health | 骨架可启动、认证全链路正确、安全项达标 |
| M2 自选股/自选基金看板 | watchlist_item CRUD、添加弹窗联想搜索、批量实时行情、基金净值、删除/排序/分组、看板 UI 视觉 | 数据正确 + 批量限频 + 视觉符合第 4 章规范 |
| M3 快速诊断 chat | chat_session/chat_message 模型、chat 编排（agim CLI + bgjob 调 harness）、个股/基金诊断、AI 报告展示 | **chat 若仍为降级态（未接真实 harness / 返回 mock 报告），整组标注「条件通过（降级态）」，逐项列出恢复条件，见 M3-09** |
| 跨切面 | 限频规避、fund-dossier 禁用、端口基线、fin-data 不暴露公网 | 全轮贯穿，任一 fail 需阻断放行 |

验收轮 A 判定口径：M1、M2 全部检查项 pass（或 N/A 有书面理由）为「通过」；M3 允许「条件通过（降级态）」但必须逐项登记降级范围与恢复条件，不得静默放行。

---

## 2. 逐条检查项

### 2.1 M1 · 项目骨架与认证（7 项）

| 编号 | 验收标准（PRD 摘录） | 验证方法 | 预期结果 | 状态 |
|---|---|---|---|---|
| M1-01 | 「后端可启动于 :8002，建表可执行，`/openapi.json` 可用」（11 章 M1-1；**迁移前**原文写 SQLite + Alembic） | 启动 services/myfund 后执行：`curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8010/api/health` 与 `curl -s http://127.0.0.1:8010/openapi.json \| head -c 500`；确认 `init_db()` 幂等建表（无 Alembic；默认 MySQL，`DB_ENGINE=sqlite` 可回滚） | health 返回 200（含服务名/版本/DB 连通状态）；openapi.json 返回 200 且含 auth/watchlist/chat 相关 path；建表无报错 |  |
| M1-02 | 「本地注册 → 登录 → 拿到 JWT → 访问受保护接口成功」（11 章 M1-2） | ① `curl -s -X POST http://127.0.0.1:8010/api/v1/auth/register -H 'Content-Type: application/json' -d '{"username":"atester","password":"Passw0rd123"}'`；② 同法 POST /auth/login 取 access_token；③ `curl -s http://127.0.0.1:8010/api/v1/watchlist/items -H "Authorization: Bearer $TOKEN"` | ① 201 且返回 user；② 200 返回 access（24h）+ refresh（30d）；③ 200 返回 JSON 数组（空列表亦可），非 401 |  |
| M1-03 | 「错误密码/未知用户有明确错误提示」（3.3） | ① 用错误密码登录已注册用户；② 用不存在用户名登录；③ 用已注册 username 再次注册 | ① 401 + 明确 message（如「密码错误」）；② 401 + 明确 message（如「用户不存在」）；③ 409 + message（如「用户名已存在」），三处均非 500 |  |
| M1-04 | 「JWT 过期后访问被拒」（11 章 M1-4；10.3 安全） | 用 pyjwt 本地生成一个 exp 已过去的 token（同 secret），`curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8010/api/v1/watchlist/items -H "Authorization: Bearer $EXPIRED"`；另抽查正常 token 校验签名（篡改一位字符） | 过期 token → 401（含「token 过期/无效」类提示）；篡改 token → 401；正常 token → 200（对照 M1-02） |  |
| M1-05 | 「密码以 pbkdf2 哈希落库，库内无明文」（11 章 M1-4；10.3「pbkdf2（sha256，≥260000 迭代）+ 随机盐」） | 注册测试用户后查 `user.password_hash`（生产/测试：`mysql` 连 `myfund` / `myfund_test_local`；**迁移前**本条用 `sqlite3 myfund.db "SELECT …"`）；核对哈希格式与迭代数；再用 passlib/werkzeug `check_password_hash` 校验；全库 grep 确认无明文密码字段 | password_hash 形如 `pbkdf2:sha256:260000$<salt>$<hash>`（或等价 passlib 格式），迭代数 ≥260000，盐为随机值；库内无明文/弱哈希（md5/sha1）；校验函数对正确密码返回 True |  |
| M1-06 | 「Google OAuth 全链路可用；无/错 state 回调被拒绝（CSRF 校验生效）」（11 章 M1-3；10.3） | 代码检查点：auth router 含 `/auth/google/login`、`/auth/google/callback`；未配置 GOOGLE_CLIENT_ID 时：`curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8010/api/v1/auth/google/login`；配置后：带错误/缺失 state 访问 callback（`?code=x&state=wrong`） | 未配置凭据 → **501** + 明确提示「Google OAuth 未配置」；配置后正常链路走 302 到 Google；错误/缺失 state → 4xx 拒绝（CSRF 生效），不建号不登录 |  |
| M1-07 | health/就绪探活（骨架可运维性，对照 10.4 可观测） | `curl -s http://127.0.0.1:8010/health`；观察响应字段与启动日志 | 200，返回 status=ok、版本、DB 连通；日志含结构化字段（request_id） |  |

### 2.2 M2 · 自选股/自选基金看板（9 项）

| 编号 | 验收标准（PRD 摘录） | 验证方法 | 预期结果 | 状态 |
|---|---|---|---|---|
| M2-01 | 自选股 CRUD：「添加/删除标的」「删除/排序/分组基本操作可用，数据正确持久化」（2.1；11 章 M2-4） | ① `POST /api/v1/watchlist/items` body `{"symbol":"sh600519","asset_type":"stock","name":"贵州茅台","market":"A"}`；② `GET` 列表；③ `PATCH /items/{id}` 改 sort_order；④ `DELETE /items/{id}`；⑤ 重启服务后再 GET | ① 201；② 列表含新项；③ 200 且顺序变化；④ 204；⑤ 重启后数据仍在（MySQL 持久化；**迁移前**本条写 SQLite），删除项不复活 |  |
| M2-02 | 自选基金 CRUD（2.1「添加/删除标的」，M2-3「基金看板展示净值」） | 同上流程，`POST {"symbol":"510300.SH","asset_type":"fund","name":"沪深300ETF","market":"A"}`；基金详情入口返回净值（走 fund/nav 原子端点） | 基金项 CRUD 全通；详情/看板返回净值（单位净值/日期），非空非 500 |  |
| M2-03 | 「添加标的弹窗支持代码/名称搜索（A 股/港股/美股/ETF/基金混输识别）」（11 章 M2-1；4.5 模态交互） | 前端添加弹窗依次输入：`600519`、`腾讯`、`00700`、`AAPL`、`510300`；观察联想候选；后端核对搜索接口入参（名称→代码反查走 `tushare/stock/basic` 等） | 五类输入均返回正确候选（A/港/美/ETF/基金均识别）；选中的 symbol 与资产类型正确写入 watchlist_item |  |
| M2-04 | 去重（数据正确性，对照 9.2 symbol 唯一语义） | 对同一用户重复 `POST` 相同 symbol 两次；代码检查 repository 层唯一约束（user_id + symbol） | 第二次 409（或幂等返回已存在），列表无重复项；DB 层有唯一约束兜底 |  |
| M2-05 | 「自选看板一次请求拉取全部自选实时行情（`realtime/quotes` 批量），现价/涨跌正确」（11 章 M2-2；10.2「批量行情一次拉取…禁止逐标的循环请求」） | 自选池加 3+ 只不同市场标的，刷新看板：抓包/后端日志确认仅一次 `GET /api/v1/realtime/quotes?symbols=sh600519,hk00700,510300.SH`（或等价批量聚合）；核对返回数量与现价 | 单次批量请求覆盖全部标的（symbols 逗号拼接），无逐标的循环（日志无 N 次单标的请求）；现价/涨跌幅与腾讯源核对一致 |  |
| M2-06 | 涨跌色「绿涨红跌」（4.1 涨跌色：涨=绿 `#00BD7D` 系，跌=红；11 章 M2-2） | UI 检查：造一只上涨、一只下跌标的，对比行情头/指标卡文字色 | 上涨标的数值为绿（`#00BD7D` 系），下跌为红；无涨跌（0.00%）显示中性色；色值取自 token，无硬编码杂色 |  |
| M2-07 | 看板 UI 遵循第 4 章视觉规范（4.1–4.4） | 用浏览器 devtools 取色/量尺寸，逐项对照：页面背景 `#FCFCFC`、主内容 `#FAFAFA`、顶栏 `#FEFEFE`、侧栏 `#F7F7F7` 约 250px、描边 `#E7E7E8`、卡片白底圆角 8–12px + 轻阴影、输入框填充 `#F2F2F2` 描边 `#E3E3E3`、主按钮实心绿 `#00BD7D`、主文字 `#141414`/`#3F3F40`、次级 `#707070` 系 | 抽查 ≥8 个 token 与规范一致（允许 ±2 色差内的工程近似）；侧栏激活项绿强调（约 `#50AE80`）；无「典型表格」呈现（数据用列表/指标卡） |  |
| M2-08 | 基金看板净值：`fund/nav`（11 章 M2-3；6.1 基金诊断） | 基金看板加载时抓后端日志/网络面板，确认调用 `tushare/fund/nav`（或经服务端聚合）；核对净值数字与数据频率标注 | 净值展示正确；fund/portfolio 季度更新等低频数据有「数据频率」标注（对照 6.2 限制表） |  |
| M2-09 | dossier 回退可用性（对照 6.1 一键综述 + 6.2 限制规避） | ① 个股详情走 `GET /api/v1/composite/stock-dossier?code=600519&preset=full` 正常返回；② 模拟 dossier 500/超时（后端 mock 或临时断开），刷新详情页 | ① 详情含报价 + PE/PB + 资金流 + 研报等完整字段；② 页面不白屏，自动降级为原子端点拼装（daily-basic + fina/indicator + aspd/moneyflow 等），缺失字段有降级提示 |  |

### 2.3 M3 · 快速诊断 chat（9 项）

| 编号 | 验收标准（PRD 摘录） | 验证方法 | 预期结果 | 状态 |
|---|---|---|---|---|
| M3-01 | 「用户提交自然语言问题 → 创建会话 → 异步诊断 → 前端展示结构化报告」（11 章 M3-1；5.5 接口） | ① `POST /api/v1/chat/sessions`；② `POST /api/v1/chat/sessions/{id}/messages` body `{"content":"帮我拆一下贵州茅台"}`；③ `GET /api/v1/chat/sessions/{id}/messages/{mid}` 轮询；④ 前端查看报告 | ① 201 返回 session；② 202 且 message status=pending、返回 mid；③ 状态流转 pending→running→done（或 failed 见 M3-07），done 时 content 为结构化报告；④ 报告按「分段解读 + 支撑数据 + 免责提示」渲染 |  |
| M3-02 | 「多轮追问上下文可用（同 session 关联）」（11 章 M3-5） | 同一 session 内连续提交 2 个问题，第二个问题引用第一个的标的（如「那它估值贵吗」）；检查后端携带 session 历史 | 第二个问题的诊断能结合前文标的，非孤立回答；会话历史可回看（GET session 消息列表完整） |  |
| M3-03 | bgjob job 生命周期（5.3 架构；10.1「所有 chat 诊断经 bgjob 管理」） | 提交问题后：查 chat_message.bgjob_id 非空；`"${AGIM_HOME:-$HOME/.agim}/scripts/bgjob" status <bgjob_id>`；观察 running→done 状态迁移；确认报告产出后 job 退出 | bgjob_id 正确落库且可查；job 状态正常流转并退出（退出码 0）；报告产出与 job 完成时序一致 |  |
| M3-04 | 「每次诊断保留 bgjob 日志（含退出码），可回溯」（11 章 M3-4；10.1） | `"${AGIM_HOME:-$HOME/.agim}/scripts/bgjob" tail <bgjob_id>`；检查 bgjob 数据目录 `${AGIM_HOME}/bgjobs` 下日志文件 | 日志含 stdout/stderr 与退出码；通过 bgjob_id 可回溯该次诊断全过程；结构化日志含 request_id / user_id / bgjob_id（对照 10.4） |  |
| M3-05 | 「单次诊断设超时（如 120s）」（5.4；10.1） | 造超时场景（mock harness 睡眠 >120s），提交问题后计时观察状态 | 超过 120s 任务被标记 failed（或超时提示），不无限挂起 running；前端在合理时间内收到失败态 |  |
| M3-06 | 「崩溃自恢复：任务异常退出 → 标记 failed → 自动重试成功或明确失败提示」（11 章 M3-3；10.1「≤3 次，指数退避」） | 提交问题后人为 kill harness 进程（模拟崩溃），观察后端重试行为与日志 | 自动重试 ≤3 次、间隔指数退避；最终成功产出报告，或标记 failed 且前端有明确失败原因提示；重试次数/时间戳有日志可查 |  |
| M3-07 | 熔断与错误降级（5.4「连续失败触发熔断」；10.1） | 连续制造 N 次诊断失败（如反复 kill），检查后端熔断开关；随后恢复后再提交 | 连续失败触发熔断（拒绝/排队新任务并提示「服务暂不可用」），不刷爆 harness；恢复后自动解除，新任务可正常提交；失败任务均不静默挂起 |  |
| M3-08 | 诊断内容含个股事实数据（6.1「个股诊断基于 stock-dossier…+ 深挖端点」；1.3「只讲事实」） | 对 `600519` 发起诊断，报告中的现价/PE/PB/资金流/研报数字与 `stock-dossier` 与深挖端点返回值逐项抽查对比 | 报告数字与数据源一致（抽查 ≥3 个字段），非凭空生成；报告含「发生了什么/为何重要/今天观察什么」结构且含免责提示（不做买卖建议）；基金诊断走 fund 原子端点拼装 |  |
| M3-09 | 降级态条件通过判定（本轮边界：chat 若仍为降级态） | 先判定现状：真实 harness 是否接入、报告是否真实数据、bgjob 是否真实落库。若未接入，登记降级范围 | 若为降级态：M3-01~M3-08 逐项标「条件通过（降级态）」，并附恢复条件清单：① 接入 agim CLI + bgjob 生产 harness；② 报告数据来自 stock-dossier/深挖端点（非 mock）；③ bgjob 日志真实落盘；④ 超时/重试/熔断逻辑有真实触发路径。恢复条件全部满足前，M3 不计入全绿 |  |

### 2.4 跨切面（4 项）

| 编号 | 验收标准（PRD 摘录） | 验证方法 | 预期结果 | 状态 |
|---|---|---|---|---|
| X-01 | 限频规避：「批量行情一次拉取」「dossier 节流」「港股日线 1 次/小时限频缓存 + 节流」「ASPD ≥1s 间隔，不批量刷」（10.2） | 日志/抓包检查：看板刷新为单次批量请求（对照 M2-05）；港股日线重复访问是否命中本地缓存（短 TTL）；ASPD 相关请求间隔 ≥1s；`web/quote` 依赖服务端 5s 节流 + 24h 缓存（代码检查调用是否走 fin-data 缓存） | 无逐标的循环请求；港股日线同日内不重复打源；ASPD 无连发；dossier/web-quote 未绕过缓存直接刷源 |  |
| X-02 | ⛔ fund-dossier 禁用：「`composite/fund-dossier` 稳定 500 → **禁用**，用 fund/nav+portfolio+manager 拼装」（6.2；13 章附录） | 代码检查：grep services/myfund 与 chat 编排，确认无 `fund-dossier` 调用；运行时抓包确认基金诊断只走 fund 原子端点 | 代码与运行流量均无 fund-dossier 调用；基金诊断用 nav/portfolio/manager/basic 拼装且可用 |  |
| X-03 | 端口基线（任务基线 8010；PRD 草案 8.3 为 8002） | `ss -tlnp \| grep -E ':(8000|8002|8010)'`；确认 services/myfund 监听端口与前端代理配置一致 | 服务监听于 8010（若实际为 8002 等其他端口，记录实际值并确认前端/部署脚本一致，不出现端口错配） |  |
| X-04 | 「免鉴权 fin-data 的暴露控制：仅绑定 127.0.0.1，myfund 作为唯一访问方…本期内不暴露 fin-data 到公网」（10.3） | `ss -tlnp` 检查 fin-data :8000 监听地址；检查防火墙/网关（iptables、云安全组）与部署脚本 | :8000 仅绑定 127.0.0.1（无 0.0.0.0/公网 IP）；无对外暴露 fin-data 的网关/端口转发配置；myfund 为唯一调用方 |  |

---

## 3. 三轮验收节奏说明

| 轮次 | 覆盖里程碑 | 侧重 | 判定口径 |
|---|---|---|---|
| 验收 A | M1 + M2 + M3（本轮） | **功能正确性**：认证链路、CRUD 与去重、批量行情与涨跌色、UI 视觉 token、chat 请求链路与事实数据、跨切面红线（限频/fund-dossier/端口/fin-data 暴露） | M1/M2 全绿 + 跨切面全绿为通过；M3 允许「条件通过（降级态）」但须登记恢复条件；任一跨切面 fail 阻断放行 |
| 验收 B | M3–M4 | **稳定性与边界**：harness 崩溃自恢复/重试/熔断/超时压力测试、自动化任务调度（W1/W3/W6 触发与结果回看）、失败落日志、限频在并发下的表现、权限与多用户隔离 | 稳定性项全绿；并发/边界场景无静默失败；自动化任务失败原因可展示 |
| 验收 C | M5 + 全量回归 | **体验与收尾**：消息通道占位、订阅权益开关、端到端全链路回归（注册→自选→chat→自动化→通道）、NFR 全量复测、性能（看板 p95<500ms）、安全复测、文档与一键部署脚本 | 端到端无阻塞 + 性能/安全达标 + 部署脚本可一键起 services/myfund + apps/myfund-web；M3 若此前为条件通过，本轮须转全绿或明确立项遗留 |

> 轮次间原则：A 的跨切面红线在 B/C 每轮回归一次；C 轮须复核 A 轮全部「条件通过」项的恢复情况。
