# MyBot 微投研

账号级动态研究应用，与 Bot 资料库、普通聊天、ExpertCall 分开。入口位于左下「连接应用」上方；目录、生成、运行均用弹窗，手机自适应。目录与运行可叠放。

## 本期能力

- 输入需求后，首次生成先由 MyBot 整理目标、数据、交互和验收条件，再把原始需求和补充说明交给应用生成器。原始需求保留在应用和版本记录中。
- 真实浏览器功能测试及结构化 DOM / 可访问性 / console 检查；P2 额外捕获桌面、手机 PNG，按管理员策略交给同一编码模型做视觉评审。
- 内置版本化组件与 Coding Skills 参考库，按需搜索、读取，不扩大应用权限。详情见 [组件库说明](micro-research-coding-library.md)。
- 编码前用 `invstbot_plan_requirements` 登记研究目标、功能、数据需求和可执行验收用例。服务器核对数据能力；未知、未配置或不支持的能力不能算作通过。
- 功能、界面与业务验收通过后进入私有候选预览；可继续修改或丢弃。通过候选和扣点记录在同一事务持久化，不依赖本地临时文件。
- 「保存草稿」与「发布」分开。服务器再次核对测试证据与文件摘要；已保存草稿只向所有者开放，显式发布才改变分享内容。
- 保存不可变版本，支持运行、刷新、再生成、修改、删除。
- 「修改」可从已通过候选或指定保存版本继续。先读取页面和配置、提交检查结论和修改步骤，再局部编辑。旧版验收用例被继承，不能通过删减用例绕过回归；未产生代码变化时不扣点。「再生成」从空白工作区重做，不影响已有发布版本。
- 每个已保存版本记录当时的需求、保存时间和涉及的文件。新保存的修改也记录修改摘要。所有者可在修改弹窗翻看历史，Bot 可在下一轮查阅这些记录。
- 匿名分享跟随**已发布版本**，历史中可以恢复旧版发布，版本号保持递增。生成、预览、保存草稿均不改变分享；草稿、验收计划和私有提示词不会出现在公开响应中。
- 行情、基础分析、公开网页无头读取、管理员登记的公开只读 MCP 工具。
- 普通聊天不注册 coding 工具。运行态也不提供 coding、持仓、自选、邮件或交易权限。
- 编码会话保存数据库检查点。服务中断后继续同一次生成，沿用原模型、用量、调用次数和截止时间；长会话压缩保留原始需求与已接受的验收约定。

## 运行状态机与观测

`app/micro_research_state.py` 是 run 状态迁移的唯一权威。数据库状态保持 `queued / running / passed / failed / stopped / discarded / saved / published`，合法迁移为：

```text
queued → running | failed | stopped
running → passed | failed | stopped
passed → saved | discarded
saved → published
```

其他迁移（跳过 running 直接 passed、终态回退等）一律 409。接口在 run 上附 `lifecycle`，在应用上附 `phase`，按产品阶段投影：

```text
drafting → generating → validating → candidate → draft_saved → published
失败：failed_retryable | failed_terminal（另有 stopped / discarded）
```

`generating` / `validating` 在租约失效且可恢复时带 `interrupted: true, action: "resume"`。失败码集中登记，每个码给出 `retryable` 和 `action`（`retry` / `edit_request` / `recharge` / `contact_admin` / `new_app`）。未登记的异常文本一律落为 `generation_failed`，不会把栈或供应商信息写进 run。

每次编码会话都是一次 `surface=microapp_build` 的 harness run（`agent_harness.execute_async_agent_run`），`run_id=micro-{run_id}`，`trace_id=trace-micro-{run_id}` 在恢复时保持不变。阶段切换、每次模型调用和终态都作为 harness 关联事件发出，并写入结构化日志 `micro_research.stage` / `micro_research.run`（`app_id / run_id / version / stage / duration_ms / error_code / trace_id`），不记录提示词、代码或地址。进度条目带 `ts`（毫秒），前端据此显示阶段耗时。

管理员接口 `GET /api/admin/micro-research/health?hours=24` 返回跨进程的成功率、失败码分布与耗时分位（来自 `micro_research_run`）、当前进程的阶段耗时聚合，以及浏览器池状态（见下）。

## 浏览器池

自测、业务验收、截图与网页读取都会启动一次性沙箱 Chromium。`app/micro_research_browser_pool.py` 在每个进程内限制并发浏览器数，排队按先到先得：

| 环境变量 | 默认 | 含义 |
| --- | --- | --- |
| `MYBOT_MICRO_BROWSER_SLOTS` | 2 | 同时运行的浏览器数（1-16） |
| `MYBOT_MICRO_BROWSER_QUEUE` | 8 | 最多排队数，超过立即拒绝 |
| `MYBOT_MICRO_BROWSER_WAIT_SECONDS` | 45 | 单次排队最长等待 |

排队满或超时返回 `browser_pool_exhausted`。浏览器运行时本身启动失败（`BrowserLaunchError`、runner 不可用）连续 3 次后熔断 60 秒，期间直接返回 `browser_unavailable`；页面自身的脚本错误、超时不计入熔断。两种码都会让本次生成以可重试失败结束并退还积分，不会被当作代码缺陷消耗修复轮次。

`health` 的 `browser` 字段包含静态预检、Playwright 版本钉（必须与 `requirements.txt` 的 `playwright==1.58.0` 一致）和池状态（占用、排队、拒绝计数、熔断、排队/占用耗时分位）。`POST /api/admin/micro-research/browser-probe` 通过池真实启动一次浏览器检查固定静态页，用于部署后验证。

## 金样回归集

`app/micro_research_golden_cases/` 是固定的小应用样本，每个目录含 `manifest.json`、`index.html` 和 `case.json`（原始需求、需求计划、自测断言、预期结论）。正样本（单只行情、输入查询估值、多股排序对比、纯计算器）必须通过全部关卡；负样本（外链脚本、需求缺场景、假刷新、硬编码价格、无错误态、主按钮非品牌色）必须在指定关卡、以指定错误码被拒。任何一侧失配都算回归。

```bash
cd services/invstbot
python -m app.micro_research_golden             # 真实浏览器，退出码非 0 即回归
python -m app.micro_research_golden --offline   # 仅静态契约与需求关卡
MICRO_BROWSER_INTEGRATION=1 python -m pytest tests/test_micro_research_golden.py
```

修改 `micro_research_validation.py`、`micro_research_requirements.py` 或 QA 运行器时必须跑真实浏览器版本。

部署机每日 03:40（Asia/Shanghai）由 systemd timer 跑一次真实浏览器版本：

```sh
cd services/invstbot
mkdir -p logs
sudo cp deploy/micro-golden.service deploy/micro-golden.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now micro-golden.timer
sudo systemctl start micro-golden.service   # 立即跑一次验证
```

服务读取与 API 相同的 `.env` 和 `/etc/myfund-prod.env`（含 `MYBOT_MICRO_BROWSER_WS`），入口为 `python -m app.micro_research_golden_schedule`。每次结果写入工作区 `golden/latest.json` 和 `golden/history.jsonl`（保留 90 次），`health` 的 `golden` 字段显示最近一次结果，超过 36 小时未运行时 `stale: true`。

告警：配置 `MYBOT_MICRO_GOLDEN_ALERT_WEBHOOK`（飞书或钉钉机器人地址按原生格式发送，其他地址收到 `{"text": ...}`）。回归、浏览器不可用或运行异常时告警，列出失配样本和期望/实际关卡；失败后的第一次通过发送恢复通知。退出码 0 通过、1 回归、2 浏览器不可用、3 异常，日志在 `logs/micro_golden.log`。

## 对话卡片与分享

Bot 对话里提到微投研时，助手可以附一张卡片（`app/micro_research_chat.py`，表 `micro_research_chat_card`）：

- `micro_app_list`（只读，所有 bot 回合可用）列出当前用户的应用、发布版本和是否可分享。
- `micro_app_card`（仅用户回合）附卡片，每轮最多 3 张：`show` 展示已有应用；`create` 新建应用并立即开始生成；`edit` 立即在同一 `app_id` 上开始修改，完成后成为新版本，版本链不变。生成与面板走同一路径（`start_generation`）和同一计费：开始前做积分预检，积分不足时不建应用；自带模型不扣积分；并发或频率超限时不留下空应用。不会自动发布。

卡片只存 `app_id` 与意图，`GET /api/mybot/bots/{id}/runs` 每次按当前状态回填 `micro_apps`（标题、阶段、版本、分享路径），应用删除后卡片显示为已删除。只有存在已发布版本且已开启分享时才返回 `share_path`；草稿永远不会出现在公开页。卡片支持行内预览（运行已发布版本，没有则运行最新保存版本，仅对所有者可见）、打开到微投研工作区、复制分享链接。生成中的卡片每 5 秒刷新阶段，完成后提示保存或查看失败原因。

公开页 `/micro-share/{token}` 只运行已发布版本，提供复制链接、全屏和「我也做一个」入口。

## 部署

更新依赖与数据库（遵循既有 DBA-first 部署流程）：

```sh
cd services/invstbot
.venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/migrate_schema.py
bash deploy.sh install-micro-browser
```

表 `micro_research_app/run/version/audit/rate/candidate/session` 已加入 SQLite / MySQL 主 schema 和迁移表清单。P1 新增 `micro_research_candidate` 与 `micro_research_app.published_version`：旧数据以负数哨兵幂等回填原 `latest_version`，保留已存在分享；新应用明确从未发布状态开始，不能将新草稿自动回填为发布。P2 新增 `micro_research_session`，保存会话、代码检查点、预算预留、工作进程围栏与轻量进度摘要。生产迁移仍使用项目原有的数据库环境与生产库显式放行参数。

浏览器依赖为 `playwright==1.58.0`，必要的 Linux 系统库由运维安装：

```sh
.venv/bin/python -m playwright install-deps chromium
```

### 非 root 运行浏览器

Chromium 始终启用操作系统沙箱，不使用 `--no-sandbox`。以下二选一：

1. API 本身由专用非 root 账号运行，在该账号下安装 Chromium。
2. 现有 API 保持 root，连接另一个由专用非 root 账号运行的 Playwright 浏览器服务：

```sh
# 在非 root 的专用浏览器账号下，同样安装 Playwright 1.58.0 和 Chromium。
python -m playwright run-server --host 127.0.0.1 --port 9323 --max-clients 3
```

推荐的具体做法（共享浏览器目录 `/opt/ms-playwright`、`mybot-browser` 账号、systemd 单元、环境文件、验证命令）见 `services/invstbot/docs/agim-harness-deployment.md` 的「浏览器运行时（Playwright）」一节，myfund 与 invstbot 共用同一个 worker。注意自测 runner 设置了 `PYTHONNOUSERSITE=1`，`pip install --user` 装的 Playwright 对它不可见；预检会报 `playwright_hidden_from_browser_runner`。

将它打印的完整 WebSocket 地址写入 **API 服务的服务器配置**：

```sh
MYBOT_MICRO_BROWSER_WS=ws://127.0.0.1:9323/
```

以实际输出的地址为准。该服务具有浏览器控制权限，应只监听本机/受保护网络，不能公开到互联网；跨主机连接要求 `wss://`。客户端固定传入启用沙箱的启动参数，只创建新的隔离 browser context，不复用已登录浏览器。浏览器服务的 Playwright 版本须与 API 一致。

缺少浏览器、沙箱不可用或配置错误时，生成失败关闭，不能保存为可运行应用；依赖预检在模型调用前执行。预检不代替真实浏览器自测。普通聊天继续可用。

## 外部 MCP 配置

仅支持 Streamable HTTP JSON-RPC（JSON / SSE 响应），不执行外部 CLI、stdio 命令或用户上传服务代码。服务和工具都必须由管理员预先登记，且明确承诺该组工具只返回公开数据。

```sh
# 仅结构示例；不是可直接使用的真实服务。
MYBOT_MICRO_MCP_SERVERS='{"public-research":{"name":"公开研究数据","url":"https://mcp.example.com/mcp","public_data":true,"read_only_tools":["quote","company_profile"],"bearer_env":"MICRO_PUBLIC_RESEARCH_TOKEN"}}'
```

`bearer_env` 可省略；若配置，只存服务器环境变量名，凭据正文留在服务器环境中，不进入 HTML、提示词、分享 JSON 或工作区。授权头只发往配置的 HTTPS 端点，MCP POST 不跟随重定向。`public_data` 不为 true 的配置不会开放。`read_only_tools` 是权威白名单，不依赖第三方工具自报的只读提示。

未配置任何 MCP 时，列表为空，调用返回受控拒绝，不模拟服务。首期没有连接管理 UI；管理员通过部署配置维护，修改后重启服务。

## 应用与数据契约

应用包仅两个 UTF-8 文件，HTML / CSS / JS 内联：

```json
{"schema_version":1,"title":"公司观察","summary":"公开行情与基础指标","entry":"index.html","layout":"adaptive","permissions":["quote","basic_analysis","web_read","mcp_read"]}
```

按实际使用声明权限。app_id、版本、作者、账单、自测证据由服务器维护，模型不能提交这些字段。每文件 256 KiB、包合计 384 KiB。

```js
const result = await invstbotMicro.quote({symbol: '600570', market: 'CN'});
// result = {instrument: {...}, quote: {price, change_pct, as_of, ...}}
const facts = await invstbotMicro.basicAnalysis({symbol: '600570', market: 'CN'});
// facts = {status, instrument, modules: {fundamentals, valuation, quote}}
// 模块包含 metrics / items / missing / limitations，字段允许缺失。
const page = await invstbotMicro.webRead({url: 'https://example.com/research', selector: 'main'});
const servers = await invstbotMicro.mcp({action: 'list'});
const tools = await invstbotMicro.mcp({action: 'list', server: 'public-research'});
const data = await invstbotMicro.mcp({server: 'public-research', tool: 'quote', arguments: {symbol: '600570'}});
```

股票市场为 CN / HK / US，行情保留更新时间和港股延迟说明。基础分析只投影公开的行情、财务和估值，剔除内部数据源与请求端点。缺失时显示缺失，不补假行情或假零值。

网页读取只支持公开 HTTP(S) GET、端口 80/443；不登录、不提交表单、不携带用户 cookie。地址在 DNS 解析及 socket 建连时核验并固定公开 IP；重定向和子资源也走相同 broker，拒绝内网、环回、metadata 等地址。浏览器 context 保持 offline，子请求经受控 HTTP broker 取回并 fulfill。禁下载和 WebSocket，限制时间、子请求数及字节数。返回提取文本，不返回可在宿主执行的网页脚本。

数据桥校验声明权限、请求结构、会话标识与 frame.source。公开请求按应用和全站分别限流。双层 opaque-origin iframe 通过 CSP 哈希授权产物原有脚本，并在执行前关闭 WebRTC。面板运行需 HTTPS 或本机安全上下文；单个应用最多包含 128 段脚本。

## 生成与账单

- 专用会话提供工作区文件读取、搜索、局部编辑和自测工具。整文件写入仅用于新建或再生成。修改任务用 `invstbot_plan_edit` 提交方案，可用 `invstbot_edit_history` 读取已保存版本的私有历史。
- 功能自测在可操作页面上至少执行一项有预期结果的交互，运行层检查持久加载和隐藏页面。视觉检查分别以桌面和窄屏尺寸打开应用。浏览器自测使用隔离的模拟数据，真实数据和公开分享的验收在预发布环境单独执行。
- `invstbot_coding_library` 的目录和搜索只返回元数据；按需读取单个组件或开发 Skill 的指定章节。生成记录保存使用的资源版本和摘要，便于追踪。组件是参考实现，仍需按本次需求接线并完成自测。
- 截图视觉评审另取 960×720 与 360×640 两张真实 PNG，仅以隔离模拟公开数据渲染。截图正文只用于本次多模态请求，不放入普通聊天、数据库检查点、进度接口或公开分享；记录保留摘要、哈希、视口和问题列表。单张最多 1 MiB、合计最多 2 MiB。截图评审检查可见布局、可读性与层次，不代替交互、数据或业务验收。
- 视觉策略为 `off`、`advisory`、`required`，默认 `advisory`。建议性评审展示发现的问题，但不会单独阻止合格候选；必须通过模式下，可修复问题回到编码循环，不可验证或未通过时不能扣点生成候选或发布。图片不受支持、模型回复不合规、预算不足或截图失败均明确标记为不可验证，不能当作通过。截图调用使用同一编码模型，实际用量纳入原任务预算和计费。
- 业务验收在独立 Chromium context 执行闭合的动作/断言 DSL，数据型应用覆盖正常、空数据、缺字段、上游错误、慢响应五类场景。核对实际 bridge 参数、显示值、刷新次数和排序，慢响应检查初始加载态。旧用例随保存版本继承；需求和验收证据均与产物摘要绑定。没有指定小数位的显示值按数值比较（`100.00`、`1,234.50` 等同 100、1234.5）；指定小数位时仍按格式化文本精确匹配。
- 自测失败时返回 `diagnostics`（最多 20 条，每条不超过 300 字符），说明命中的元素、溢出的选择器和宽度、实际文本、console.error 摘要、交互为什么被判为无变化等。业务验收的失败用例另附自己的 `diagnostics`。静态检查报告具体能力名与行号（`script_capability_forbidden:fetch@L12`），并跳过注释、字符串、正则字面量、对象键和普通对象的成员（如 `r.top`、`item.location`）。
- 编辑会清空全部自测结果（`self_tests_invalidated`），但沿用最近一组断言：下一次不带断言的 `invstbot_test` / `invstbot_visual_qa` 自动带上它们；提交新断言则替换旧断言。沿用的断言随会话检查点保存。`assert_green` 失败会指明缺少哪一项（如 `self_test_not_green_for_current_artifact:visual_qa:stale`）或哪些业务用例未通过。
- 公开股票行情及基础分析有内置数据契约。基金、黄金、视频/OCR、定时调度及私有数据尚无对应执行契约，不伪装为实现。公开网页和只读 MCP 需要声明精确来源并实际完成对应只读调用，保存来源读取凭证；这仍不等于核验数据准确性或未来可用性。
- `invstbot_bash` 是受限工作区命令语法，支持 pwd / ls / cat / grep / 测试别名，**不启动任意 shell 或解释器**。
- 拒绝工作区外路径、symlink / hardlink、敏感文件、额外包文件和超额内容；写操作记录审计摘要。
- 默认最多 150 次模型调用、8 次修复（初次检查之外）、60 分钟，累计输入输出最多 400 万 token，其中输出最多 51.2 万；单次输出最多 32,768 token，且受所选模型自身输出上限约束。上下文最多 40 万字符，单轮最多 12 个工具调用。
- 应用尚无已保存版本时，需求整理最多发起一次不带工具的模型调用，最多 20 秒、1024 输出 token。调用和已报告的用量纳入同一次生成的预算与结算。预算不足、整理超时或整理结果不可用时，生成器使用原始需求。
- 每次送模前，除最近一轮工具调用外，达到 2000 字符的历史工具参数和工具结果会换成短占位（保留路径、标的、成功与否等摘要）。最近一轮保持原文，便于模型继续修改。占位可重复识别，不会被再次包一层。不因此提高字符上限。
- 历史接近上下文上限或达到 1500 条消息时，按完整工具轮次压缩；有余量时用同一模型整理决策、已完成工作和待办，否则采用结构化压缩。保留初始系统规则、原始需求、当前文件摘要、验收约定与最近的完整工具轮次；不拆散工具调用及返回。`invstbot_session_state` 可分页查阅当前需求、验收、文件摘要、参考摘要和资源版本。摘要仅为参考，不能覆盖原始需求或当前代码。
- 管理员在 Myfund 后台「Harness 配置 → 微投研面板开发预算」修改这些上限。新任务记录提交时的预算快照。排队阶段有 120 秒启动期限；P2 会话第一次开始执行时冻结完整生成时限对应的绝对截止时间，恢复不延长。升级前没有快照的任务沿用旧预算。
- 编码模型与 bot 对话同一顺序解析：应用所属 bot 的自带模型（BYOK）→ 账户默认自带模型 → 平台模型。使用自带模型时不扣积分（与对话一致），费用由用户的模型服务商结算；预算、并发和失败处理不变。解析结果在首次执行时写入会话，恢复时沿用同一模型；该模型被删除或停用时以 `coding_model_unavailable` 失败。`GET /api/mybot/micro-apps/generation-model?bot_id=` 返回 `{byok, model}`，生成对话框据此显示「使用你自己的模型，不扣积分」。
- 每次调用前估算本次输入和工具定义的 token 占用，再从剩余总额度分配输出。使用模型回复需要完整的输入和输出用量，按现有模型单价和缓存折扣一次结算。
- 送模前原子预留调用次数和输入、输出预算。中断且未知用量的调用继续保守占用预算，不会凭空记作客户费用；仅模型已报告的实际用量参与结算。恢复和压缩均不会重置额度。
- 结算前核对通过自测的文件及版本剩余容量，成功扣点与 `passed` 状态在同一事务提交。失败不收生成点；已产生扣点以同一账单幂等退款，不增加购买/赠送累计值。
- 取消、超时和进程恢复都先检查状态，成功提交后不会误退；退款失败标记 `refund_pending` 并由恢复扫描重试。
- 用户可停止排队或运行中的生成。数据库先写停止与退款围栏，工作进程轮询该状态并取消模型/浏览器等待，后到的工作进程不能重新扣点或发布。结算与停止争用相同锁，已成功结算的候选保留成功状态和实际费用。
- 编码和截图评审的模型临时错误仅对 408/429/500/502/503/504 有限重试（每个请求最多重试 2 次），每次尝试计入原调用次数和时间上限；重试计数也随检查点保留。鉴权、请求错误不重试；相同产物和失败连续重复时先提示改变方案，继续无进展则停止并按失败退款。
- 已开始执行的会话在完整工具轮次后保存代码、协议消息、需求、验收、修改计划及进度；开始验证前也保存检查点。60 秒工作进程租约由 15 秒心跳续期。租约失效后，后台扫描或所有者的「继续生成」可恢复同一 run；每次接管使用独立工作区和新围栏，旧进程不能写进度、审计或结算。重启后的停机时间计入原截止时间，不额外延长。未开始执行的排队任务仍使用 120 秒启动期限；主动停止与服务中断不同，停止后不能恢复。
- 运行和打开分享不调用模型，不扣生成点。网页/MCP服务自身可能有服务方配额，仍须由部署方维护。

每账号最多 50 应用、2 个并发生成，每应用最多 1 个并发；每小时 20 次生成。每应用保存版本与候选合计限 5 MiB，结算前检查容量；会话状态和代码检查点分别最多 2 MiB，每个 run 的接管工作区只保留当前及上一代；进入终态清空会话代码及消息大字段，只留预算与诊断摘要。工作区保留最近 8 份终态草稿，审计保留 7 日。下一次任务失败或停止，应用库仍可找回之前通过的候选。删除释放版本、候选、会话和工作区；生成中或退款未结清时不允许删除。

## API

管理员接口（既有管理员认证）：`GET /api/admin/micro-research-config` 返回当前配置、默认值、可配置范围和更新信息；`PUT` 接受需要修改的预算字段并合并保存。不影响普通聊天配置，不需要新增数据库表或列，配置存于既有 `app_settings`。

```json
{"max_calls":150,"max_repairs":8,"max_seconds":3600,"max_total_tokens":4000000,"max_output_tokens":512000,"max_context_chars":400000,"max_reply_tokens":32768,"max_tool_calls":12}
```

独立的 `GET /api/admin/micro-research-config/quality` 返回当前视觉策略、默认值与更新信息；`PUT` 接受 `{"vision_mode":"off|advisory|required"}`。Myfund 后台同一配置页可编辑。策略存于既有 `app_settings`，保存后只对下一次新建任务生效；运行中及恢复的任务保留提交时快照。

所有者接口（既有用户认证）：

| 路径 | 方法 / 用途 |
|---|---|
| `/api/mybot/micro-apps` | GET 账号列表 / POST 创建 |
| `/{id}` | GET 详情 / DELETE 删除 |
| `/{id}/generate` | POST 生成/再生成（`prompt`）或继续修改（`instruction`）；后者可指定 `base_run_id` 或 `base_version`，两者互斥 |
| `/{id}/runs/{run_id}` | GET 进度、测试及账单状态 |
| `/{id}/runs/{run_id}/runtime` | GET 所有者私有候选预览 |
| `/{id}/runs/{run_id}/data` | POST 按该候选自身权限读取公开数据 |
| `/{id}/runs/{run_id}/stop` | POST 停止生成，返回实际终态及退款结果 |
| `/{id}/runs/{run_id}/resume` | POST 无请求体，恢复已释放或租约失效且未到期的同一运行；不新增任务、不重新获得预算 |
| `/{id}/runs/{run_id}/discard` | POST 丢弃未保存候选，不修改已有发布 |
| `/{id}/history` | GET 已保存版本的需求与修改记录，可用 `before_version` 翻页 |
| `/{id}/save` | POST `{run_id}`，只保存通过的候选为私有草稿 |
| `/{id}/publish` / `/{id}/rollback` | POST `{version}`，发布或恢复该保存版本 |
| `/{id}/runtime` | GET 所有者最新已保存绿版 |
| `/{id}/versions/{version}/runtime` | GET 所有者指定保存版本预览 |
| `/{id}/versions/{version}/data` | POST 按该版本自身权限读取公开数据 |
| `/{id}/data` | POST `{method,params}`，受限数据桥 |
| `/{id}/share` | POST 创建分享 / DELETE 吊销 |

表内 `/{id}` 路径以前述 `/api/mybot/micro-apps` 为前缀。公开接口 `GET /api/public/micro-apps/{token}`、`POST /api/public/micro-apps/{token}/data`；公开页面 `/micro-share/{token}`。两类运行壳共用组件。分享读取使用 no-store，下一次打开/刷新只解析公开指针。`latest_version` 是最新保存版本，`published_version` 是公开版本；回退发布不会减少前者。

## 验证与上线验收

云端浏览器验收和发布门禁见 [TestSprite 安装与验收手册](mybot-testsprite-installation.md)。

```sh
# 后端离线合约；真实 browser 测试另用 MICRO_BROWSER_INTEGRATION=1。
PYTHONPATH=. DB_ENGINE=sqlite python -m pytest -q tests/test_micro_research*.py
# 前端
cd ../../apps/mybot-web
npm test
npm run build
```

`scripts/check-micro-research-ui.py` 与 `scripts/check-micro-sandbox.py` 是可重复的浏览器 QA，使用明确标为 MOCK 的 API 夹具，不代表真实模型/行情/MCP已经验收。后端 browser 测试同样只使用隔离夹具，包含允许的公开网页 broker 和拒绝路径。

上线环境还须配置 MyBot 模型、数据服务、浏览器及实际 MCP 服务，使用真实账号验证：创建 → 需求计划 → 多场景验收 → 私有预览 → 保存草稿 → 发布并匿名打开 → 增量修改/保存但分享仍为旧版 → 显式发布新版 → 恢复旧版 → 吊销。另验收停止、失败零扣点/退款、重启后同 run 恢复、长会话压缩、权限拒绝及真实外部只读调用；以实际多模态模型验证三种视觉策略和真实用量。没有真实配置时，不把夹具通过称为真实数据、真实模型或真实 MySQL 部署验收通过。
