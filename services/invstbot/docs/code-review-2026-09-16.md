# myfund 代码审查报告（第三轮，2026-09-16）

> 范围：`services/invstbot`（FastAPI 后端）+ `apps/myfund-web`（React 前端）。
> 基线：`main@a5b5a3d`。本轮**不重复** 09-01（`docs/code-review-2026-09-01.md`）与 09-08（`CODE_REVIEW_REPORT.md`）已列出的问题，
> 重点放在两轮之后新增/大改的面（工作流数据接口/脚本节点、免登录分享、附件正文展开、Telegram/QQ/飞书通道、策略版本、支付回调、积分账本与对话计费、前端登录态），
> 并对上两轮 P0/P1 的修复做回归核对。

---

## 1. 结论（TL;DR）

**整体基线仍然不错**：路径穿越、SQL 参数化、产物 CSP 沙箱、图表渲染契约、`web_fetch` SSRF 防护、脚本子进程最小环境等做得比多数同规模项目细。
但本轮在"新增能力"上找到了 **6 个 P1**、**16 个 P2**，并确认上一轮有 **2 项修复没有真正落地**：

| 级别 | 编号 | 一句话 |
|---|---|---|
| **P1** | [P1-1](#p1-1) | 工作流 `data_api` 节点 = 登录用户对 fin-data 的**任意路径 GET/POST 代理**；fin-data 对 127.0.0.1 免鉴权，可触发其 cron 任务运行、纸面交易导入等写操作 |
| **P1** | [P1-2](#p1-2) | 飞书/钉钉 webhook URL 与 SMTP host 由用户填写，**未做内网/回环校验**（`web_fetch` 已有的 `public_http_url_error` 没有复用），可 SSRF 到 fin-data / 元数据服务 |
| **P1** | [P1-3](#p1-3) | 用户正文里手写的 `[图片附件：…]` / `[文件附件：…]` 仅校验"在上传根目录内"，**未限定到本人目录**：可让模型读取他人头像（路径可预测）、探测他人文件是否存在（09-01 P0-2 修复不完整，已 PoC 验证） |
| **P1** | [P1-4](#p1-4) | `strategy_revision` 版本号 `SELECT MAX+1` 后 `INSERT`，并发下 MySQL 抛 `Duplicate entry`；仓库自带并发测试在 MariaDB 上稳定失败 |
| **P1** | [P1-5](#p1-5) | 工作流 `data_script`/`watch` 节点的 `params` 原样传给模板脚本，`user_id` **不由服务端覆盖**：任一用户构造 `{"user_id": 受害者}` 再点 `/watch/test`，即可同步拿到他人自选股/自选基金全表（legacy 轨道有 `params["user_id"]=uid`，工作流轨道漏了） |
| **P1** | [P1-6](#p1-6) | `init_db()` 每次启动执行 `DELETE FROM user_point_transaction …GROUP BY user_id,type,IFNULL(ref_id,'')`，而 `admin_adjust` 流水**从不写 `ref_id`** → 同一用户第二笔起的管理员调账流水在下次重启时被**静默删除**（余额不变，账本/审计不可逆丢失）。**已在本 PR 止血**（见该条"修复记录"） |
| P2 | [P2-1](#p2-1) | `expand_file_attachments` 在 `async def chat` 里同步解析 PDF/Word/Excel/antiword，**阻塞事件循环**；正文可重复同一标记约 100 次放大解析成本 |
| P2 | [P2-2](#p2-2) | 任务链把整段 snapshot 塞进环境变量 `MYFUND_TASK_SNAPSHOT`，>128 KiB 触发 `E2BIG`（`Argument list too long`），`fetch_kline.days` 无上限即可触发 |
| P2 | [P2-3](#p2-3) | `fin_data_openapi` 用 `time.monotonic()` + 初值 `0.0` 做 TTL：**主机重启后 1 小时内参数契约预检全部静默失效**（生产 systemd 开机自启正好命中） |
| P2 | [P2-4](#p2-4) | 免登录分享页 SSR 用 `re.sub(repl=字符串)` 注入标题，首条消息含反斜杠即 `re.error` → 500 |
| P2 | [P2-5](#p2-5) | 维护模式放行名单缺 `/api/auth/captcha`，而生产登录强制图形码 → **维护期间无人能登录**（含管理员） |
| P2 | [P2-6](#p2-6) | `MYFUND_KEY_ENC_KEY` 只是启动门禁，`model.api_key` 与通知通道密钥仍明文落库（09-01 P1-31 未真正落地） |
| P2 | [P2-7](#p2-7) | `_read_token_version` 任何异常都返回 0 → 数据库抖动时 token 吊销校验被静默关闭 |
| P2 | [P2-8](#p2-8) | `web_fetch` 无响应体大小上限，`resp.text` 全量读入后才截断 |
| P2 | [P2-9](#p2-9) | 登录 IP 限流依赖 `request.client.host`；uvicorn 监听 127.0.0.1，是否拿到真实 IP 取决于反代是否传 `X-Forwarded-For`（仓库内无法确认）——若没有，则 8 次失败即**全站登录锁 5 分钟** |
| P2 | [P2-10](#p2-10) | 迁移无台账：手工 SQL（执行记录写在注释里）+ 启动期 `ADD COLUMN` 双轨并行 |
| P2 | [P2-11](#p2-11) | 对话扣点挂在**状态轮询端点**上：客户端拿到答案后不再轮询终态、或从会话历史读答案，就**不扣点**；`partial`（已耗 token 的降级结果）一律不计费 |
| P2 | [P2-12](#p2-12) | 前端 `OAuthCallback.jsx` 仍接受 `?token=&username=&id=` 直接落登录态（后端早已只发一次性 `code`）→ **登录 CSRF / 会话固定**：诱导受害者点链接即以攻击者账号登录 |
| P2 | [P2-13](#p2-13) | `/chat?q=…` 打开即自动发送：一条链接就能让已登录用户**替攻击者发出任意对话**（扣受害者点数、可携带附件标记 / `@auto` 命令） |
| P2 | [P2-14](#p2-14) | `_ip_blocked` 漏掉 `100.64.0.0/10`（CGNAT / 阿里云元数据 `100.100.100.200`），`web_fetch` 可直达；P1-2 若照建议复用该函数会一并继承此缺口 |
| P2 | [P2-15](#p2-15) | 聊天热路径每个请求都跑 `_ensure_chat_session_columns`：2 次 `information_schema` 判列 + 全表 `UPDATE chat_session … WHERE updated_at IS NULL` + 全表 `SELECT … WHERE session_uuid IS NULL` + 索引探测，且被调用两遍 |
| P2 | [P2-16](#p2-16) | 构建期 `_dry_run_fetch` 用 `os.environ.copy()` 起子进程：DB 口令、`JWT_SECRET`、LLM key 全量下发，与 `run_script` 的白名单环境策略脱节（当前只跑固定模板，属纵深防御缺口） |

回归核对（详见 §3）：09-01 的 P0-1/3/4/5 与 P1-1/7/8/9/16/22/23 均已落地；**P0-2 只修了一半、P1-31 只加了门禁没加加密**。

### 1.1 处置状态（2026-09-16，本 PR 第二批：P1、P2 全部处理）

原则：**只堵漏洞、不改业务契约**。工作流照常能调 fin-data 数据接口、脚本节点照常读本人自选、通知通道照常发到飞书/钉钉/邮箱、
历史数据（明文密钥、无 `ref_id` 流水、含 `user_id` 的旧节点定义）全部向后兼容。每条都附了回归测试。验证：MariaDB `run_tests.sh`
**169 模块 167 OK**——仅剩 §2.2 里早已列出的两个存量失败模块（`app.tests.test_notify` 3 例陈旧断言、`app.tests.test_watch_messages_hours`
1 例 mtime flake），在基线 `main@a5b5a3d` 上以同样方式失败，与本 PR 无关；§2.2 中另外两个失败模块（`test_automation_versions` → P1-4、
`test_fin_data_param_contract` → P2-3）已随修复转绿。SQLite 模式除 MySQL-only 模块外同样通过；前端 `npm test` 756 用例 + `vite build` 通过；
`ruff check app --select E,F --ignore UP009,E402,E501,F401,F841`（`scripts/verify.sh` 门禁）通过。

| 编号 | 处置 | 关键改动 | 对业务的保护 / 兼容点 |
|---|---|---|---|
| P1-1 | ✅ | `workflow_runner.py`：GET 只放行 `/api/v1/` 下段级合法且归一化一致的路径，排除 `cron/admin/jobs/mirror/quality` 等运维族；POST 只放行查询型白名单（`screen/execute`、`macro/query`、`onepage/interpret`、`fund-market-ai-pick`、`qieman/tools/*`），`MYFUND_WORKFLOW_FIN_POST_ALLOW` 可扩 | 保存期只拒绝 `..`、`//`、空白、`?`、`#` 等穿越形状；`fin-data` 全部数据面 GET 与现有查询型 POST 不受影响；模板/非 v1 历史路径仍按原逻辑运行期降级，旧定义可打开可保存 |
| P1-2 / P2-14 | ✅ | `agent_tools_web.public_host_error` + `_ip_blocked` 改 `not is_global`（补 `100.64/10`、IPv4-mapped、NAT64）；`notify._validate_config` 与发送前对飞书/钉钉 webhook、`smtpHost` 校验 | 公网目标不受影响；DNS 解析失败**不拦保存**（交给真实发送报错）；内网部署可设 `MYFUND_NOTIFY_ALLOW_PRIVATE_TARGETS=1` |
| P1-3 / P2-1 | ✅ | `uploads.resolve_owned_path/owned_image_paths`：标记路径必须落在 `uploads/<user_id>/`；`expand_file_attachments(user_id)`、`_encode_image_part(user_id)`；chat 入口 `asyncio.to_thread` 解析、同路径只展开一次、单条 ≤16 个附件、PDF 只读前 300 页 | 本人附件的标记/展开/vision 行为不变；他人目录存在与否响应一致（不泄露存在性） |
| P1-4 | ✅ | `strategy_platform._next_revision_version`：MySQL `SELECT strategy … FOR UPDATE` 串行化后锁定读 MAX；SQLite no-op UPDATE 拿写锁；`_insert_revision` 唯一键冲突最多重试 3 次 | 版本号语义不变（仍单调递增）；`test_concurrent_edits_allocate_monotonic_unique_versions` 在 MariaDB 稳定通过 |
| P1-5 | ✅ | `workflow_sentinels.execute_script` 经 `scoped_script_params` 强制 `user_id = 任务归属人`（归属未知则删键）；`evaluate_sentinels(user_id=…)`，运行器/盯盘轮询/`watch/test` 三处显式传入，未传按 `task_id` 查表 | 节点保存**不拒绝**含 `user_id` 的历史定义；本人自选/基金脚本结果与之前一致 |
| P1-6 | ✅（第一批） | 见该条"修复记录" | 不改 schema、不改写入路径 |
| P2-2 | ✅ | `scripts_runner.snapshot_env`：snapshot > 64 KiB 改写 `.last_output.json` / `snapshot.json` 并传 `MYFUND_TASK_SNAPSHOT_FILE`；`_common.load_snapshot()` 按 文件 → `.last_output.json` → env 合并；`fetch_kline.days ≤ 2000`、`fetch_news.page_size ≤ 200` | 小 snapshot 仍走环境变量（旧任务包里复制的 `_common.py` 也能读 `.last_output.json`）；参数超上限**截断**而非报错 |
| P2-3 | ✅ | `fin_data_openapi._spec_cache_ts` 初值 `None` | 缓存 TTL 语义不变；重启后首个请求即拉取 spec |
| P2-4 | ✅ | `main.py` 分享页 `re.sub(repl=lambda …)` | 标题含 `\`、`\g<0>` 等原样输出（HTML 转义后） |
| P2-5 | ✅ | 维护模式放行 `/api/auth/captcha`、`/api/auth/me`、`/api/auth/login/code*`；`POST /shares/artifact/{token}/close` → `/api/shares/artifact/{token}/close` | 前端 `client.js` 只调聊天分享的 `/api/shares/{token}/close`，artifact close 无前端调用方；旧路径 POST 返回 404/405 |
| P2-6 | ✅ | `secret_store.py`（AES-256-GCM，前缀 `enc:v1:`）；`model.api_key` 与通道 `authCode/appSecret/botToken/secret/clientSecret` 写侧加密、读侧透明；`init_db` 一次性把存量明文转密文（幂等，失败只告警） | **未配置 `MYFUND_KEY_ENC_KEY` 时读写明文直通，本地开发不变**；历史明文继续可读；口令变更导致解密失败时 LLM 调用 503 并提示重填，列表掩码显示"无法解密"，重填即恢复 |
| P2-7 | ✅ | `auth._read_token_version/_bump_token_version` 失败抛 503 并回滚改密 | DB 正常时零变化；仅 DB 故障窗口由"放行旧 token"变为"暂时拒绝" |
| P2-8 | ✅ | `web_fetch` `client.stream()` + 2 MiB 字节上限 + 非文本 `Content-Type` 直接拒绝 | 文本页面抓取行为不变，超限截断并提示 |
| P2-9 | ✅ | IP 维度锁只对"同 IP ≥3 个不同账号失败"生效；`client.host` 为回环/未指定地址时不参与 IP 维度并打一次 WARNING | 反代未传 `X-Forwarded-For` 时不再可能全站锁；单账号锁不变 |
| P2-10 | ✅ | `schema_migrations.py` 台账表 + `init_db` 对未登记 `migrations/*.sql` 打 WARNING（MySQL 非重置启动；对纯 `ADD COLUMN`/`CREATE TABLE IF NOT EXISTS` 顺带探测对象是否存在）；`migrate_schema.py --list-migrations/--mark-applied/--unmark-applied` | **只提醒不执行**；服务账号无 CREATE 权限时一行提示不阻断；`MYFUND_SKIP_MIGRATION_CHECK=1` 可关；SQLite 不告警。上线后请 DBA 对 9 个历史迁移执行一次 `--mark-applied` |
| P2-11 | ✅ | `_run_chat_agent_job` partial 收尾按上游**真实** usage 以 `job_id` 计费；`finalize_orphan_chat_jobs` 入库孤儿答案时同步计费；轮询端点保留为兜底 | `consume_points` 以 `job_id` 幂等，三条路径不会双扣；无真实 usage 的 partial（全部 attempt 在拿到响应前失败）**不按字数估算收费** |
| P2-12 / P2-13 | ✅ | 前端删 `OAuthCallback` 的 `?token=` 分支，只走 `code` 换 token 并以 `/api/user/me` 为准；`/chat?q=` 只预填输入框并清掉 URL 参数 | Google 登录正常流程不变；"带问题跳转"仍可用，只是需用户点击发送 |
| P2-15 | ✅ | `chat._ensure_chat_session_columns` 进程内只跑一次；`db.py` 回填前 `SELECT 1 … LIMIT 1` 探测 | 首个请求仍做自检，行为不变；轮询端点不再每次扫表 |
| P2-16 | ✅ | `script_subprocess.spawn_task_script`：`build_planner._dry_run_fetch` 与 `run_script` 共用环境白名单 + `start_new_session`/`killpg` 超时 | 模板脚本只依赖 `MYFUND_TASK_*`/`PYTHONPATH`/`FIN_DATA_BASE_URL` 等白名单变量，构建期 dry-run 结果不变 |

**上线核对项**（不改代码）：① 生产 `.env` 已有 `MYFUND_KEY_ENC_KEY`，首次启动会一次性加密存量密钥——**先备份**；之后不要更换口令（换了需重填全部 key）。
② 启动日志会出现一次 `schema_migrations 台账有 9 个 … 未登记` WARNING，由 DBA 核对后 `scripts/migrate_schema.py --mark-applied <文件名> --note <执行记录>` 登记即消失。
③ 若通知通道曾填内网 webhook/SMTP（自建网关），需设 `MYFUND_NOTIFY_ALLOW_PRIVATE_TARGETS=1`；若工作流依赖白名单外的 fin-data POST 接口，用 `MYFUND_WORKFLOW_FIN_POST_ALLOW` 追加。

---

## 2. 审查方法与客观信号

### 2.1 方法

- 通读上两轮报告，`git log --since=2026-09-08` 圈定变更热点后逐文件精读：`payment.py`、`points.py`、`auth.py`、`uploads.py`、`chat.py`（附件/门禁段）、`agent_runtime.py`（vision 编码段）、`share_routes.py`、`html_report.py`、`artifact_charts.py` + `static/artifact-charts.js`、`artifacts.py`、`scripts_runner.py`、`workflow_runner.py`、`notify.py`、`agent_tools*.py`、`db.py`、`db_engine.py`、`fin_data_openapi.py`、`strategy_platform.py`、`main.py`、`maintenance.py`；前端 `api/client.js`、`ChatStream.jsx`、`HtmlArtifactPreview.jsx`、`SkillsAdmin.jsx`、`lib/skillsAdmin.js`、`lib/highlight.js`、`Login.jsx`。
- 对关键结论写了一次性 PoC（临时目录 + 直接调用函数，未起服务、未改仓库），见 §4 各条"复现"。
- 用 AST 扫描 router 依赖注入，确认所有 `/api/**` 路由（除白名单）都挂了 `get_current_user` / 签名 QS。
- 另按"脚本沙箱与工作流执行 / 通知渠道 / Agent 运行时 / 数据层 / 前端"五个切面做了并行专项复审；专项复审提出的每一条都回到源码逐行核实后才收录进 §4–§6，**未能独立核实的放在 §6.1 单列**，不计入 P1/P2 数量。

### 2.2 测试与静态检查

| 项目 | 结果 | 备注 |
|---|---|---|
| 后端（本机 MariaDB `myfund_test_local`，`run_tests.sh`） | 模块级 **160 OK / 4 FAIL** | 4 个失败模块均为真实问题或测试陈旧：`tests.test_automation_versions`（→ P1-4）、`tests.test_fin_data_param_contract`（→ P2-3）、`app.tests.test_notify`（3 条断言未随 Telegram/QQ 特性更新）、`app.tests.test_watch_messages_hours`（`lru_cache` 以 `st_mtime_ns` 为键，同秒两次写入命中旧缓存，测试 flake） |
| 后端（SQLite 模式） | 模块级 153 OK / 11 FAIL | 多出的 7 个失败是 MySQL-only 测试用 `RuntimeError`/`assert` 而不是 `skipTest` 退出 |
| 前端 `npm test` | **756 / 756 通过** | |
| `ruff check app`（无仓库配置，默认规则 + `S,B,BLE,DTZ`） | 1489 条（975 可自动修复） | 大头是 `UP045/UP006` 注解风格、`F401` 未用 import ×162、`RUF100` 无效 noqa ×168；`S608` 66 处 f-string SQL 抽查均为常量表/列名拼接，未见用户输入进 SQL 文本 |
| `npm audit --omit=dev` | 3 moderate | `echarts <6.1.0`（GHSA-fgmj-fm8m-jvvx，仅 `lines` 系列 HTML tooltip；本项目只用 line/bar/pie/candlestick 且 `renderMode: "richText"`，**不受影响**）、`react-router 6.30`（`<Link>`/`navigate` 反斜杠 open redirect；`Login.jsx` 的 `from` 来自 `location.state` 而非 URL，**不受影响**） |

---

## 3. 上两轮 P0/P1 修复回归核对

| 上轮编号 | 结论 | 依据 |
|---|---|---|
| P0-1 邮箱验证码不比对 | ✅ 已修 | `auth.py:398-419` `compare_digest` + 长度比对 |
| **P0-2 vision 读任意本地图片** | ⚠️ **修了一半** | `agent_runtime.py:979-987` 只要求路径在 `UPLOAD_DIR` 下，未限定到 `uploads/{当前用户}/`。09-01 报告原文明确写了"他人目录"，但修复没覆盖 → 本轮 [P1-3](#p1-3) |
| P0-3 `PYTHONPATH`/`LD_PRELOAD` 注入 | ✅ 已修 | `scripts_runner.py:175-187` 黑名单 + `:860` 最后强制 `PYTHONPATH`；`env` 现在由 runner 构造（`:2249-2258`），不再来自 `task.json` |
| P0-4 LLM 直接写回 `.py` | ✅ 已修 | `fix_task_script`（`scripts_runner.py:1547-1640`）只改 `task.json` 的 `params`/`pipeline`，脚本只能从模板拷贝。遗留：`validate_fixed_script` 变成死代码（见 P3） |
| P0-5 任务锁仅进程内 | ✅ 已修 | `automation_runner.py:1211-1239` `exec_lease_until` 条件 UPDATE 抢租约 |
| P1-1 `ALLOW_LEGACY_REGISTER` 默认开 | ✅ | `config.py:90-92` 生产默认 False |
| P1-7/P1-8 `?token=` 完整 JWT / 签名不绑用途 | ✅ | `auth.py:280-316` 仅 Bearer 或按接口绑定 `purpose` 的短时签名 |
| P1-9 无 token_version | ✅（有缺口） | 已加列并校验，但读取失败静默为 0 → [P2-7](#p2-7) |
| P1-16 `append_prompt_entry` 无归属 | ✅ | `automation.py:479-487` |
| P1-22 每用户并发 job | ✅ | `chat.py` `_user_chat_slots` |
| P1-23 完整 prompt 落盘 | ✅ | `chat.py:214-218` `_safe_prompt_for_log` |
| **P1-31 `api_key` 明文** | ⚠️ **只加门禁没加加密** | `config.py:487-495` 生产无 `MYFUND_KEY_ENC_KEY` 拒绝启动，但整个 `app/` 没有任何地方用它加密；`models.py:214-263` 仍明文 INSERT/UPDATE → [P2-6](#p2-6) |

---

## 4. P1（建议本迭代处理）

<a id="p1-1"></a>
### P1-1 工作流 `data_api` 节点是对 fin-data 的任意路径 GET/POST 代理

- **位置**：`workflow_runner.py:61`（`_SAFE_FIN_PATH_RE = ^/api/[A-Za-z0-9_./-]+$`）、`:275-299`（`_data_api_spec`，`endpoint/method/params` 全部取自用户保存的节点 `data`）、`:1002-1011`（`_safe_fin_path`）、`:477-502`（`_fin_post_json/_fin_get_json` 直接拼 `FIN_DATA_BASE_URL + path`，不带任何鉴权头）、`:1135-1262`（执行）。`parse_workflow`（`:642-814`）只校验图拓扑，不校验 `endpoint`。
- **问题**：
  1. 正则允许 `..`，而 httpx 0.28 会做 dot-segment 归一化：`/api/../admin/x` 实际请求 `/admin/x`（已验证）。即便不用 `..`，`/api/` 下所有路径都放行，包括 fin-data 的写接口。
  2. 允许 `POST` + 任意 JSON body（`raw_params`）。
  3. fin-data 的鉴权中间件对 `127.0.0.1` **完全放行**（`services/fin_data/app/http_security.py:57-60, 110-116`），而 `FIN_DATA_BASE_URL` 默认就是 `http://127.0.0.1:8000`（`config.py:69`、`.env.example:5`）。所以 myfund → fin-data 的每个请求都是"管理员"。
  4. 与同仓库的 agent 工具 `fin_data_query` 形成明显不一致：后者有 `validate_fin_data_path`（`agent_tools.py:2716-2731`：仅 `/api/v1/`、禁 `..`/`//`、禁写操作词、GET-only）。工作流这条路绕开了全部限制。
- **影响**：任一登录用户保存一个 `data_api` 节点 `{"endpoint": "/api/v1/cron/tasks/5/run", "method": "POST"}` 并运行工作流，即可触发 fin-data 的定时任务立即执行（`fin_data/routes/cron_routes.py:160-166`，无 body、无额外鉴权）；类似还有 `/api/v1/sentiment/refresh`（15–30 s 重算，DoS 放大）、`/api/v1/admin/stats/reset`、`/api/v1/paper-trade/positions/import|runs/execute`、`/api/v1/cron/tasks`（POST 建任务）等。响应会被截成 2000 字符回填到报告里，读侧也能拿到部分数据。
- **复现**（不起服务）：
  ```python
  from app.workflow_runner import _safe_fin_path, _data_api_spec
  spec = _data_api_spec({"id": "a", "data": {"endpoint": "/api/../api/v1/admin/stats/reset", "method": "POST"}})
  _safe_fin_path(spec)   # -> '/api/../api/v1/admin/stats/reset'（放行）
  # httpx 归一化后实际 URL: http://127.0.0.1:8000/api/v1/admin/stats/reset
  ```
- **建议**：
  - 工作流节点复用 `validate_fin_data_path`（`/api/v1/` 前缀、禁 `..`、禁写操作词），并且**默认只允许 GET**；`POST` 仅对显式白名单（目前只有 `_SCREEN_EXECUTE_PATH = /api/v1/screen/execute` 有正当需求）放行。
  - 保存工作流时（`parse_workflow`）就校验并拒绝非法 `endpoint`，不要等到运行期静默降级。
  - 中期：myfund 调 fin-data 带 `X-Fin-Data-Token`，fin-data 侧关掉 localhost 免鉴权（或至少对写接口不免）。这也是 [P1-2](#p1-2) 的根治。

<a id="p1-2"></a>
### P1-2 通知 webhook / SMTP 目标未做 SSRF 校验

- **位置**：`notify.py:277-289`（`_webhook_url`/`_normalize_webhook_config`）、`:1467-1535`（`_validate_config`，只检查非空）、`:611-625`（飞书 `client.post(webhook, json=payload)`）、`:656-673`（钉钉，还把 `?timestamp=&sign=` 拼在用户 URL 后）、`:441-488`（`EmailAdapter` 连接用户给的 `smtpHost:smtpPort`）。
- **问题**：`agent_tools_web.py:85-118` 已经有一份完整的 `public_http_url_error`（禁 localhost、私网、link-local、DNS 解析后再查 IP），通知模块没有复用。用户可把 webhook 填成 `http://127.0.0.1:8000/api/v1/cron/tasks/5/run`、`http://169.254.169.254/...` 或内网任意地址，然后点"测试通道"（`/api/notify/channels/{id}/test`，`notify.py:2408`）让服务器替他 POST。
- **影响**：配合 fin-data 的 localhost 免鉴权（同 P1-1），这是一个可触发状态变更的 SSRF；HTTP 状态码与 JSON 里的 `code/msg` 会回显到测试结果里（`SendResult.error`），可用来做内网探测。
- **建议**：`_validate_config` 对 feishu/dingtalk 的 webhook 调 `public_http_url_error`，并额外限定 host 白名单（`open.feishu.cn`、`open.larksuite.com`、`oapi.dingtalk.com`）；SMTP host 至少禁回环/私网。`httpx.Client` 默认不跟随重定向，这点是对的，保持。

<a id="p1-3"></a>
### P1-3 用户正文里的附件标记只校验"上传根目录"，可跨用户读文件（P0-2 修复不完整）

- **位置**：
  - `uploads.py:253-287` `apply_attachments`：只**追加**服务端生成的标记，不清洗用户正文里已有的 `[图片附件：…]`/`[文件附件：…]`。
  - `uploads.py:485-515` `expand_file_attachments(prompt)`：**没有 `user_id` 参数**，`resolved.relative_to(root)` 只到 `UPLOAD_DIR`。
  - `agent_runtime.py:979-987` `_is_allowed_image_path`：同样只到 `UPLOAD_DIR`。
  - `chat.py:1832-1836`：`has_image` 直接由 `message_has_image_marker(用户正文)` 决定；`:1910` 展开；`:1940` `extract_image_paths(stored_message)` 取图。
  - `chat.py:174-183` 输入门禁正则不拦附件标记。
- **前置条件**：攻击者需知道上传根的绝对路径。这一点**零成本**：自己上传一次，会话 `content` 里就带 `[图片附件：/abs/path/uploads/<自己id>/<hex>.png]`（前端 `ChatStream.jsx:103-130` 只是隐藏显示，API 原样返回）。用户 ID 是自增整数，头像固定名 `avatar.{png|jpg|jpeg|gif|webp}`（`uploads.py:172-186`），而头像接口本身是鉴权的（`auth.py:319-321` 短时签名）。
- **影响**：
  1. 发送 `请描述这张图 [图片附件：<root>/7/avatar.png]` → 模型收到用户 7 的头像（可能是真人照片）并描述。
  2. `[文件附件：<root>/7/<32hex>.pdf]` → 若 id 已知（例如聊天分享/日志泄露），正文被展开进 prompt。
  3. `[文件附件：<root>/N/avatar.png]` 返回文案随文件是否存在而不同（原样标记 vs "格式暂不支持自动解析"）→ 用户存在性/是否设头像的探测。
- **复现**（临时 `MYFUND_UPLOAD_DIR`，直接调函数）：
  ```
  has_image marker accepted: True
  image paths -> encode allowed: [('/tmp/poc-uploads/7/avatar.png', True)]   # 攻击者 user_id=42
  expanded prompt contains victim text: True
  existence oracle differs: True
  ```
- **建议**（任选其一，推荐同时做 a+b）：
  - a. `apply_attachments` 先用 `FILE_MARK_RE`/`IMAGE_MARKER_RE` **剥掉用户正文中的一切附件标记**，只保留服务端从 `attachments[].id` 生成的标记；`has_image` 只由 `attachments` 决定。
  - b. `expand_file_attachments(prompt, user_id=...)` 与 `_encode_image_part(path, user_id=...)`（`diagnosis_kwargs` 已带 `user_id`）把 containment 改成 `relative_to(_user_upload_dir(user_id))`。
  - c. 顺手：不要把服务器绝对路径写进 `chat_session.message`；存 `uploads/<uid>/<hex>.ext` 相对路径即可，展开时再拼根目录。

<a id="p1-4"></a>
### P1-4 `strategy_revision` 版本分配竞态（MySQL 上稳定复现）

- **位置**：`strategy_platform.py:311-332`（`SELECT COALESCE(MAX(version),0)+1` → `INSERT`）、`:1222` 同模式；`schema_mysql.py:401` `UNIQUE KEY uq_strategy_revision_version (strategy_id, version)`。
- **证据**：`tests/test_automation_versions.py::test_concurrent_edits_allocate_monotonic_unique_versions` 在本机 MariaDB 上失败：`IntegrityError: (1062, "Duplicate entry '1-3' for key 'uq_strategy_revision_version'")`。这个测试的存在说明作者已经意识到并发要求，但实现没跟上。
- **影响**：同一自动化任务被两路同时保存（用户编辑 + 调度器同步 `automation_import`）时，一路 500；上层若没有重试，`strategy.current_revision_id` 与任务定义可能不一致。
- **建议**：`INSERT ... SELECT COALESCE(MAX(version),0)+1 FROM strategy_revision WHERE strategy_id=?`（单语句原子）；或对 `strategy` 行先 `SELECT ... FOR UPDATE`（MySQL）/在 SQLite 用 `BEGIN IMMEDIATE`；再兜底捕获 `IntegrityError` 重试一次。

<a id="p1-5"></a>
### P1-5 工作流脚本节点 `params.user_id` 不由服务端覆盖 → 跨用户读自选股/基金

- **位置**：
  - `workflow_sentinels.py:50-93` `validate_node`：`data_script`/`watch` 的 `params` 只要求"是 JSON 对象"，键不受限。
  - `workflow_sentinels.py:333-357` `execute_script`：`{"_workflow_params": data["params"], …}` 原样交给 `run_script`；`scripts_runner.py:829-837` 序列化为 `--params <json>`。
  - `templates/task_scripts/_common.py:92-105, 108-125`：`--params` 里的 JSON 对象 `params.update(extra)` **覆盖**一切。
  - `templates/task_scripts/fetch_multi.py:153-162`：无 `symbols` 时 `user_id = int(params.get("user_id"))` → `_watchlist_items(user_id)` 直查 `watchlist_item`；`fetch_watchlist_funds.py` 同模式（`list_user_funds(user_id)`）。
  - 对照 legacy 轨道：`scripts_runner.py:1916-1917` `params["user_id"] = uid` 由服务端强制写入；工作流轨道没有等价代码。
  - 出口：`workflow_sentinels.py:445-449, 474-479` 把脚本 `data` 整段 `json.dumps` 进 `materials` 并返回；`automation.py:1444-1456` `POST /api/automation/{task_id}/watch/test` **同步**调用 `evaluate_sentinels(bypass_watch_hours=True)` 并把返回值直接作为响应体（无租约、无限流）。
  - `script_library()` 返回的 `internal`/`watchVisible`（`:220-221`）只是 UI 元数据，服务端不据此拒绝任何 `scriptKey`。
- **影响**：任一登录用户保存一个 `data_script` 节点 `{"scriptKey": "fetch_multi", "params": {"user_id": 7}}`，请求一次 `/watch/test`，响应 `materials` 里就是用户 7 的全部自选（symbol/name/type/market/group_id，`fetch_multi.py:64-76` `_enrich` 会把这些字段合进每条行情）及其行情；`fetch_watchlist_funds`（元数据 `internal: true`，但服务端不拦）同理返回他人自选基金。正式调度运行时同样内容进入 LLM 报告与通知。用户 ID 自增，可枚举。本条为源码链路逐段确认（节点校验 → 参数透传 → 脚本读表 → 响应回传），未起 fin-data 做端到端复现。
- **建议**：
  - `execute_script` 服务端强制 `params = {**data["params"], "user_id": task.user_id}`（需要把 task 的 owner 传进 `evaluate_sentinels`），并在 `validate_node` 里拒绝 `params` 含 `user_id` 键。
  - `resolve_library_script` 拒绝 `internal: true` / 非 `watchVisible` 的脚本被节点引用。
  - `/watch/test` 复用 `try_acquire_task` 租约 + 每用户限流；脚本 `data` 进入响应前按 `outputs` 声明的字段裁剪，不要整段回传。

<a id="p1-6"></a>
### P1-6 每次启动删除无 `ref_id` 的积分流水 → `admin_adjust` 账本被静默清洗

- **位置**：`db.py:1659-1679` `_ensure_point_tx_unique`：`DELETE FROM user_point_transaction WHERE id NOT IN (SELECT MIN(id) … GROUP BY user_id, type, IFNULL(ref_id, ''))`，随后（仅 SQLite）建部分唯一索引。调用点 `db.py:768`（MySQL，每次非 reset `init_db`）与 `:861`（SQLite），即**每次服务启动都执行**。
- **问题**：文档字符串写的是"去重后建 UNIQUE，防双扣"，但去重键把 `NULL ref_id` 折叠成 `''`。`points.py:309-313` 的 `admin_adjust` 流水**不写 `ref_id`**（`consume`/`grant`/充值都有非空 `ref_id`，不受影响）。于是同一用户的第 2、3…笔管理员调账，在下一次重启时只剩 `MIN(id)` 那一笔。
- **影响**：`user_point_account.balance` 已经改过，不会回滚，所以用户余额正确；但账本与余额对不上，`recharge_total`（`points.py:338-345` 按 `admin_adjust` 正向 delta 求和）少算，管理员补偿/扣罚的审计记录不可逆丢失。生产每次发版重启都在悄悄执行这条 DELETE。
- **复现**（SQLite 临时库，直接调函数）：
  ```
  adjust_points(uid, +100) / (uid, -30) / (uid, +5)   # 三条 admin_adjust，ref_id 均为 NULL
  before init_db: admin_adjust rows = 3 balance = 75
  init_db()                                          # 非 reset 路径，等价于一次服务重启
  after  init_db: admin_adjust rows = 1 balance = 75
  ```
  MySQL 路径（`db.py:768`）执行的是同一条 DELETE。
- **建议**：去重语句限定 `WHERE ref_id IS NOT NULL AND ref_id != ''`（与其后建的部分索引条件一致）；`admin_adjust` 写入 `ref_id = f"admin:{uuid4}"`；并把这类一次性数据修复移出 `init_db`，改成带台账的迁移（见 P2-10）。
- **修复记录（本 PR，最小止血）**：
  - `db.py` `_ensure_point_tx_unique`：去重的分组与 DELETE 都加 `WHERE ref_id IS NOT NULL AND ref_id != ''`，NULL/空 `ref_id` 的流水不再参与去重，任何情况下不会被删；DELETE 前先用一条走 `idx_user_point_transaction_ref` 索引的 `GROUP BY … HAVING COUNT(*) > 1 LIMIT 1` 探测，**确有历史重复才执行 DELETE**——索引就位后（现网即是）每次启动只剩一次只读查询，比原先无条件全表 DELETE 更轻。
  - 未改 schema、未改任何接口与写入路径（`admin_adjust` 仍不写 `ref_id`，MySQL UNIQUE 允许多 NULL、SQLite 部分索引忽略空值，语义与之前一致）；`consume`/`grant` 的 `ref_id` 幂等防双扣不受影响。
  - 回归测试 `tests/test_points_models_admin.py::test_10/test_11`：三笔调账连跑两次去重后流水与余额均不变（旧实现下该用例失败：3 → 1）；带 `ref_id` 的历史重复仍收敛到最早一条且不碰无 `ref_id` 行（SQLite 构造脏数据验证；MySQL 侧另用临时去掉 UNIQUE KEY 的手工 PoC 验证了 DELETE 语法与结果）。
  - 验证：`tests.test_points_models_admin` / `test_db_mysql` / `test_points_aux_charge` / `test_user_profile` 在本机 MariaDB 与 SQLite 两种模式全部通过；MariaDB 非 reset 的 `init_db()`（生产启动路径）三笔 `admin_adjust` 完整保留。
  - **已被删除的历史流水无法由代码恢复**：如需找回，只能从数据库备份或 binlog 中按 `type='admin_adjust'` 回放；余额本身未受影响，不需要修正 `user_point_account`。
  - 后续（不在本次止血范围）：`admin_adjust` 补 `ref_id`、把一次性数据修复移出 `init_db`（P2-10）。

---

## 5. P2（建议近期处理）

<a id="p2-1"></a>
### P2-1 附件正文展开在事件循环里同步执行，且可被重复标记放大

- **位置**：`chat.py:1813, 1910`（`async def chat` 内直接调 `expand_file_attachments`）；`uploads.py:320-448`（pypdf / python-docx / openpyxl / xlrd / `subprocess.run(antiword, timeout=20)` 全是同步阻塞）；`uploads.py:466-482` `_inline_block` 先**全量**解析再按预算截断；`:509-512` 预算按输出块长度扣减，与解析成本无关。
- **问题**：一份 20 MB 的 PDF（上限 `UPLOAD_MAX_BYTES`）或 .doc 会让整个 uvicorn worker 停摆数秒到 20 s；`message` 上限 8000 字符（`chat_schemas.py:28`）足够重复同一 `[文件附件：…]` 约 100 次，每次都重新解析（解析结果为空/失败时每次只消耗十几个字符的预算，60 000 字符预算拦不住），`antiword` 路径下最坏 100 × 20 s。这是登录用户就能打出来的单请求 DoS。
- **建议**：`await asyncio.to_thread(expand_file_attachments, ...)` 或挪到 job 线程里；同一路径只解析一次（dict 缓存）；限制每条消息可展开的附件数（与 `attachments` 的 `max_length=8` 对齐）；PDF 限页数（如 ≤200 页）。

<a id="p2-2"></a>
### P2-2 `MYFUND_TASK_SNAPSHOT` 环境变量无大小上限 → `E2BIG`

- **位置**：`scripts_runner.py:2249-2258, 2370-2380`（每个 stage 都把 `json.dumps(snapshot)` 放进 `env`）；`templates/task_scripts/_common.py:128-142` `load_snapshot()` 其实**已经**优先读 `MYFUND_TASK_DIR/.last_output.json`，env 只是兜底。
- **问题**：Linux 单条环境变量上限 `MAX_ARG_STRLEN` = 128 KiB，超出时 `subprocess` 直接抛 `OSError: [Errno 7] Argument list too long`（本机验证 140 KiB 必现），`run_script` 归为 "脚本异常" 并重试同样失败 → 整条任务链失败。`fetch_kline.json` 的 `days` 只有 `minimum: 1` 没有 `maximum`，多标的 + 大 `days` 或 `fetch_multi`/看盘列表都可能超过。
- **建议**：去掉 `MYFUND_TASK_SNAPSHOT`（脚本改为只读文件，`_common.py` 已支持），或超过 64 KiB 时只传文件路径；给 `days` 等数量型参数补 `maximum`。

<a id="p2-3"></a>
### P2-3 `fin_data_openapi` 缓存用 `time.monotonic()` 且初值为 0 → 重启后 1 小时内预检失效

- **位置**：`fin_data_openapi.py:28`（`_spec_cache_ts = 0.0`）、`:78-86`（`now - _spec_cache_ts < 3600` 即命中"缓存"，返回 `_spec_cache = None`）。
- **问题**：Linux 上 `time.monotonic()` 是开机以来的秒数。生产由 systemd 开机自启（`docs/myfund-ops.md`），主机重启后前 3600 s 内 `load_openapi_spec()` 永远返回 `None` 且**不发请求**，`endpoint_query_parameters` 全部返回 `None`，工具参数契约预检（09-16 刚上线的 `d96b6b8`）在这一小时内完全不生效。仓库测试 `tests/test_fin_data_param_contract.py::TestOpenApiCache` 两条失败就是它在低 uptime 机器上的表现。
- **建议**：初值用 `None` 表示"从未加载"（`if _spec_cache_ts is None or now - _spec_cache_ts >= TTL`），或 `_spec_cache_ts = -inf`。

<a id="p2-4"></a>
### P2-4 免登录分享页标题含反斜杠 → `re.error` → 500

- **位置**：`main.py:549-553, 565`（`_TITLE_RE.sub(f"<title>{escaped_title}…", …)`、`_HEAD_CLOSE_RE.sub(meta_block + "</head>", …)`，`repl` 是**字符串**）；标题来源 `share_routes.py:205-211`（用户首条消息前 40 字）。
- **问题**：`html.escape` 不处理反斜杠；`re.sub` 的字符串 `repl` 会解释 `\U`、`\d`、`\g<…>` 等转义。已验证：`C:\Users\me 的估值` → `re.error: bad escape \U`。用户首句贴个 Windows 路径、LaTeX、正则，分享链接就全部 500。
- **建议**：`repl` 改为 `lambda _m: text`，或直接用 `str.replace` 定位 `<title>`/`</head>`。

<a id="p2-5"></a>
### P2-5 维护模式放行名单不完整；一条分享路由绕过维护拦截

- **位置**：`main.py:375-394` `_MAINTENANCE_ALLOW_EXACT` 有 `/api/auth/login`、`/api/auth/register`，**没有 `/api/auth/captcha`**；而 `auth.py:722-725` 生产（`ALLOW_DEV_SECRET=False`）登录**强制**图形码。
- **影响**：开维护后，token 过期的管理员也无法登录去关维护（只能改库或用未过期的 token）。同类：`/api/auth/me`、`/api/auth/login/code`（邮箱码登录）也不在名单。
- **同区块**：`share_routes.py:133` `POST /shares/artifact/{token}/close` 没有 `/api` 前缀，是唯一一个不受维护中间件与 `/api` 约定覆盖的鉴权写接口。
- **建议**：放行 `/api/auth/captcha`、`/api/auth/me`、`/api/auth/login/code*`；把 close 路由改到 `/api/shares/...`（前端一处 `client.js` 同步）。

<a id="p2-6"></a>
### P2-6 `MYFUND_KEY_ENC_KEY` 只是启动门禁，密钥仍明文落库

- **位置**：`config.py:94, 487-495`；`models.py:214-263`（`api_key` 明文 INSERT/UPDATE，读侧仅做展示掩码）；`notify.py` 通道 `config` JSON 中 `clientSecret`（QQ）、`botToken`（Telegram）、`authCode`（SMTP）、`secret`（webhook 签名）、飞书 `appSecret` 全部明文。
- **问题**：09-01 P1-31 的整改是"生产强制加密口令"，实际只强制了**配置存在**。运维看到 `MYFUND_KEY_ENC_KEY` 必填会以为库里是密文，备份/慢日志/`raw_payload` 泄露时的实际风险与之前相同。
- **建议**：真的用起来（AES-GCM 或 Fernet，前缀 `enc:` 区分新旧值，读侧透明解密，启动时一次性迁移）；覆盖 `model.api_key` 与 `notify_channel.config` 里的密钥字段。做不到就把门禁删掉，避免误导。

<a id="p2-7"></a>
### P2-7 `_read_token_version` 吞掉所有异常并返回 0

- **位置**：`auth.py:136-149`。
- **问题**：DB 抖动 / 连接池耗尽（`db_engine.py:599, 651` 会抛 `OperationalError("connection pool exhausted")`）时，函数返回 0；若签发时 `token_version` 也是 0（默认值），改密/吊销后的旧 token 在故障窗口内继续有效——失败开放（fail-open）。
- **建议**：异常时 `raise HTTPException(503)`（fail-closed），或至少把默认改成"拒绝"。

<a id="p2-8"></a>
### P2-8 `web_fetch` 无响应体大小上限

- **位置**：`agent_tools_web.py:407-455`：`resp = await client.get(current)` → `resp.text` 全量读入后再截到 `WEB_FETCH_MAX_CHARS`。
- **问题**：15 s 读超时是"两次收包之间的间隔"不是总时长，一个快速流式返回的 GB 级 URL 会先把内存吃满。重定向、内网校验这部分反而做得很好。
- **建议**：`client.stream()` + 按字节上限（如 2 MB）截断；检查 `Content-Length` / `Content-Type`。

<a id="p2-9"></a>
### P2-9 登录 IP 限流的真实性取决于反代配置（部署核对项）

- **位置**：`auth.py:719-721, 729-730`（`ip:{client_ip}` 8 次 / 5 分钟锁）；`docs/myfund-ops.md:29` `uvicorn --host 127.0.0.1 --port 8010`。
- **问题**：uvicorn 0.52 默认 `proxy_headers=True, forwarded_allow_ips=127.0.0.1`，**前提是反代设置了 `X-Forwarded-For`**。仓库里没有 nginx 配置可核对。若没设，所有人的 `client.host` 都是 `127.0.0.1`：任何人（需过图形码）连错 8 次密码，全站登录 429 五分钟，可无限续。
- **建议**：核对 nginx `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`；在 `/api/health`（DEBUG 时）或启动日志里打印一次 `request.client.host` 便于自检；IP 维度锁只对"同 IP + 多账号"生效，避免单 IP 误锁全站。

<a id="p2-10"></a>
### P2-10 迁移无台账，双轨并行

- **位置**：`migrations/*.sql`（执行记录写在文件头注释，如 `20260910_harness_badcase_scope.sql:7-8` "已执行记录: 2026-09-10 生产库 … 执行人: …"）；`db.py:701` `init_db()` 内数十处 `ADD COLUMN`/`information_schema` 判列。
- **问题**：没有 `schema_migrations` 表，环境之间是否已执行只能靠人记；`init_db` 与手工 SQL 各管一部分列，哪些约束（如 `CHECK` 枚举、索引）只存在于其中一边无从机读校验。09-08 报告 CR-Q02 只提了 `db.py` 重复代码，没提台账。
- **建议**：最小改动：加 `schema_migrations(name, applied_at)`，`init_db` 启动时列出**未应用**的 `migrations/*.sql` 打 WARNING（不自动执行也行）；新迁移一律写文件，不再往 `init_db` 里加 `ADD COLUMN`。

<a id="p2-11"></a>
### P2-11 对话扣点依赖客户端轮询到终态；`partial` 结果不计费

- **位置**：`chat.py:2097-2327` `GET /api/chat/jobs/{job_id}`（`/api/chat/status` 同契约，`:2799`）：`first_done = status == "done" and session_status != "done" and job_id not in _charged_jobs and not terminal_partial`，满足才 `charge_llm_result(...)`（`:2307-2327`）。job 线程自身（`chat.py:977-1017` partial 收尾、`:1019-1035` 正常收尾）**不扣费**，只落盘 `usage`。
- **问题**：
  1. 计费动作放在只读的查询端点里，而且不是唯一的收尾路径。客户端发起对话后不轮询（关页签、脚本调用），`chat_session.status` 停在 `running`；等 job 心跳过期后再来一次查询，走的是 `finalize_orphan_chat_jobs`（`chat.py:2141-2159` → `chat_job_recovery.py:306-361`）：它从磁盘快照把答案 `finalize_chat_message` 进会话历史、把 `chat_session.status` 置 `done`，**全程没有 `charge_*`**（该文件无任何计费调用）；回到查询端点时 `session_status` 已是 `done`，`first_done=False`。结果：答案完整入库、用户可读，点数一分不扣。普通用户"关页签再回来"就会命中；脚本用户可以**稳定零成本使用模型**。
  2. `payload["partial"] = True` 的降级结果（多次 attempt、超时后的摘要，真实消耗了 token）被显式排除在计费之外。
  3. `_charged_jobs` 是进程内 set，多 worker 下靠 `session_status != "done"` 兜底——这里没有行锁，两个并发轮询可能都通过判断（`charge_llm_result` → `consume_points` 有 `ref_id` 幂等，所以不会双扣，但依赖的是下游幂等而非这里的判断）。
- **建议**：把扣费移到 job 终态写入处（`_finalize` / 写 `status.json` 的地方，或 `chat_job_recovery` 的收尾），以 `job_id` 为 `ref_id` 幂等；`partial` 按实际 `usage` 计费；查询端点只读。

<a id="p2-12"></a>
### P2-12 前端 OAuth 回调仍接受 `?token=` 直接落登录态（登录 CSRF / 会话固定）

- **位置**：`apps/myfund-web/src/pages/OAuthCallback.jsx:20-21, 45-52`：`legacyToken = params.get('token')` → `persistAuthSession({token, username: params.get('username'), id: Number(params.get('id')), …})` → `navigate('/')`。后端 `auth.py:1002-1026` 早已改为只在 302 里放一次性 `code`（09-01 P1-7 的修复），前端这段 legacy 分支没有同步删除。
- **问题**：攻击者用自己的账号拿一个合法 JWT，构造 `https://<站点>/oauth/google/callback?token=<攻击者JWT>&username=<受害者昵称>&id=1`，诱导受害者点击。受害者浏览器无提示地进入**攻击者的账号**（页面右上角显示的是攻击者伪造的 `username`）。受害者随后上传的持仓截图、配置的模型 API key、聊天内容、绑定的通知渠道，全部落在攻击者可读的账号里。
- **建议**：删掉 `legacyToken` 分支，只走 `code` 换 token；`persistAuthSession` 后用 `/api/auth/me` 的返回覆盖 `username/id`，不要信 URL 参数。

<a id="p2-13"></a>
### P2-13 `/chat?q=…` 打开即自动发送

- **位置**：`apps/myfund-web/src/pages/Chat.jsx:10, 27`（`preset = searchParams.get('q')`）→ `hooks/useChatFlow.js:529-535`（`if (preset && !sentPreset.current) handleSend(preset)`），无任何用户确认。
- **问题**：任何人给已登录用户发一个链接，对方点开就以自己的身份发出攻击者指定的消息：扣受害者点数；正文可带 `@auto …` 创建自动化任务（`chat_auto_command.py`）、带 [P1-3](#p1-3) 的附件标记、带指向外部的 `web_fetch` 请求（把受害者的服务器出口当代理）。GET 触发状态变更 + 计费，是典型的 CSRF 面。
- **建议**：`q` 只预填输入框，不自动发送；如确需一键发送（分享"试试这个问题"场景），要求二次确认或加 same-origin 校验（`document.referrer` / 一次性 nonce）。

<a id="p2-14"></a>
### P2-14 `_ip_blocked` 漏掉 `100.64.0.0/10`

- **位置**：`agent_tools_web.py:74-82`：`is_private or is_loopback or is_link_local or is_multicast or is_reserved or is_unspecified`。
- **问题**：Python `ipaddress` 对 `100.64.0.0/10`（RFC 6598 共享地址）`is_private=False`、`is_global=False`（已验证 `100.64.0.1`、`100.100.100.200`）。阿里云 ECS 元数据服务就是 `http://100.100.100.200/latest/meta-data/`（含 RAM 角色临时凭据）；腾讯云是 `169.254.0.23`（已被 link-local 拦住）。若部署在阿里云或任何 CGNAT 内网，`web_fetch` 可直接读取。
- **建议**：改为 `not ip.is_global`（一条即覆盖 private/loopback/link-local/reserved/shared/CGNAT/文档地址段），并保留现有 DNS 解析后再查的逻辑。P1-2 的修复若复用此函数，应先改这里。

<a id="p2-15"></a>
### P2-15 聊天热路径每请求做 schema 自检与全表扫描

- **位置**：`chat.py:1306-1311` `_ensure_chat_session_columns` = `_migrate_chat_session_columns`（`db.py:138-151`：`PRAGMA table_info`/`information_schema` 判列 + `UPDATE chat_session SET updated_at=… WHERE updated_at IS NULL OR updated_at=''` + 内部再调一次 `ensure_chat_session_uuid_column`）+ 再显式调一次 `ensure_chat_session_uuid_column`（`db.py:1586-1620`：`table_columns` + `SELECT id FROM chat_session WHERE session_uuid IS NULL OR …` 全表 + `_has_unique_session_uuid` 索引探测）。调用点：`chat.py:1502, 1843, 2011, 2113, 2646, 2665`——包括每 1–2 s 一次的 job 状态轮询（`:2113`）。
- **问题**：每个聊天请求约 6 条元数据/扫描语句，其中两条对 `chat_session` 做全表 `UPDATE`/`SELECT`（`updated_at`、`session_uuid` 都没有索引），MySQL 下 `UPDATE … WHERE col IS NULL` 会对扫过的行加锁，与正在写会话的事务互相等待。会话表增长到十万级后轮询端点会先慢下来。`init_db()` 启动时已经做过这两步（`db.py:223, 673, 797, 830`），运行期兜底属于重复。
- **建议**：运行期只保留一个进程内 `once` 标志（首个请求检查一次，通过后不再执行），或干脆删掉运行期兜底；`ensure_chat_session_uuid_column` 的回填 `SELECT` 加 `LIMIT 1` 先探测再决定是否回填。

<a id="p2-16"></a>
### P2-16 构建期 `_dry_run_fetch` 子进程继承完整服务环境

- **位置**：`build_planner.py:928-952`：`env = os.environ.copy()`，只追加 `PYTHONPATH` 与 `MYFUND_TASK_PARAMS/MYFUND_DATA_PLAN`，不经 `_script_base_env`/`_sanitize_script_env`，也不设 `MYFUND_DISABLE_DOTENV`。对照 `scripts_runner.py:855-862` 的运行期策略。
- **问题**：子进程拿到 `MYFUND_DB_PASSWORD`、`JWT_SECRET`、`APP_SECRET`、LLM provider key、SMTP 口令等全部环境变量。当前 pipeline 只来自 `TYPE_SPECS` 固定模板（`build_planner.py:453, 483, 906-913`），`data/scripts` 库也由运维放置，因此**今天不可直接利用**；但这条路径与 `run_script` 的安全模型相互矛盾，未来任何一个模板脚本引入第三方依赖或被改成可配置，都会把全部密钥暴露给子进程。09-01 P0-3 的修复只覆盖了 `run_script`。
- **建议**：抽一个 `spawn_task_script(argv, extra_env, timeout)` 统一入口，`_dry_run_fetch` 与 `run_script` 共用同一份环境白名单与 `start_new_session` + `killpg` 超时处理。

---

## 6. P3（择期）

| # | 位置 | 问题 | 建议 |
|---|---|---|---|
| P3-1 | `scripts_runner.py:1352-1430` | `validate_fixed_script` + `_SCRIPT_IMPORT_ALLOW/_SCRIPT_BANNED_NAMES` 生产已无调用（仅测试引用），但 09-08 报告仍把它当作现存防护 | 删除或明确标注 legacy，避免后人误以为有 AST 沙箱 |
| P3-2 | `scripts_runner.py:876-884` | 非 `cancel_event` 路径用 `subprocess.run(timeout=…)`，超时只杀直接子进程；子孙进程继承管道会让 `communicate()` 挂住（`cancel_event` 路径已用 `killpg` 处理） | 两条路径统一走 `Popen(start_new_session=True)` + `killpg` |
| P3-3 | `db_engine.py:315-319` | `INSERT OR IGNORE` / `ON CONFLICT DO NOTHING` → `INSERT IGNORE`：MySQL 会把 NOT NULL/截断/类型错误也降级为 warning 并写入脏行，语义比 SQLite 宽 | 改写为 `INSERT ... ON DUPLICATE KEY UPDATE id=id`，只吞唯一键冲突 |
| P3-4 | `agent_tools_web.py` 全文、`chat_auto_command.py`、`facade_compat.py` | 为了让老测试 `patch("app.agent_tools.xxx")` 仍生效，生产代码里每个依赖都经 `_agent_tools_compat_attr(...)`/`resolve_facade_dependency(...)` 间接取；控制流不可静态追踪，IDE/ruff 也看不到 | 把 monkeypatch 目标改到新模块，或用依赖注入参数；测试兼容层不应留在运行路径 |
| P3-5 | `auth.py:242-248` | `APP_SECRET` 为空时文件签名 HMAC 直接复用 `JWT_SECRET`（同一密钥两个用途） | 生产强制 `APP_SECRET`，或 HKDF 派生 |
| P3-6 | `payment.py:138-153` | 验签失败的回调也会 INSERT `payment_order(status='sign_failed')`，无鉴权、无速率限制 → 可刷表 | 验签失败只写日志，或按 IP 限速 + 定期清理 |
| P3-7 | `auth.py:818-821, 860-862` | `/login/code/verify`、`/reset` 无尝试计数（8 位数字 5 分钟窗口，暴力不现实但没有硬闸） | 同一 email 连错 5 次即焚 |
| P3-8 | `apps/myfund-web/src/lib/skillsAdmin.js:97-130` | `highlightByRules` 对每个未命中字符 `src.slice(j)` 再跑全部规则，O(n²)；大文件下每次按键重算，编辑器卡死（仅管理员页面） | 用带 `lastIndex` 的 sticky 正则（`/y`）或一次性 tokenizer |
| P3-9 | 测试卫生 | ① 7 个 MySQL-only 测试用 `RuntimeError`/`assert` 而非 `skipTest`；② `app/tests/test_notify.py` 3 条断言已过期；③ `test_watch_messages_hours` 依赖 `st_mtime_ns` 变化，同秒写两次会 flake；④ 两次全量跑后 `/tmp` 留下 70+ 个 `myfund-*` 临时目录（`mkdtemp` 无 `addCleanup`） | 统一 `skipUnless(MYSQL)`；更新断言；缓存键加内容 hash；`TemporaryDirectory` + `addCleanup` |
| P3-10 | 依赖 | `echarts 5.6.x`（前端 + 后端 vendored `static/vendor/echarts.min.js` 5.6.1）、`react-router 6.30` 均有 moderate 公告；当前用法均不触达漏洞面 | 下个前端迭代顺手升级；vendored 副本升级时同步更新 `chart_script_csp` 的 hash 会自动跟随（按内容计算） |
| P3-11 | `config.py:263-278`、`scripts/migrate_sqlite_to_mysql.py:93-125` | 环境隔离门禁对 `127.*`/`localhost` 主机**完全放行**，而生产 MySQL 默认就在本机（`MYFUND_DB_HOST` 默认 `127.0.0.1`）：在生产主机上裸跑 `python -m unittest` / 任何脚本，默认库名 `myfund` 直接命中生产库；`_prod_like` 算出来没用上。迁移脚本对目标库逐表 `DELETE FROM`（`:125`）且 `--recreate` 会 `_mysql_drop_all`，没有二次确认 | 本机也要求非测试库名显式放行（`MYFUND_ALLOW_PROD_DB_NAME=1` 由 systemd 注入即可，不影响生产）；迁移脚本对非 `_test` 库名要求 `--yes-i-mean-<dbname>` |
| P3-12 | `notify.py:2933-2990` | Telegram 连接向导轮询 `getUpdates` 并把**最新一条**私聊/群聊的 `chat.id` 写入渠道：绑定窗口内任何人向该 bot（`t.me/<username>` 可被搜到）发一句话就成为收件人；期间 `get_conn()` 一直持有连接做出网 HTTP（`:2935-2985`） | `/start <一次性 nonce>` 校验后再写 `chatId`；HTTP 调用移出 `with get_conn()` |
| P3-13 | `notify.py:217-233, 2654-2684` | 飞书 OAuth `state = channel_id.hmac(channel_id)`，无 nonce/TTL/会话绑定，回调无 JWT：state 一旦出现在历史记录/日志中即可长期重放，把任意飞书账号绑到该渠道；也可反向诱导受害者把自己的 open_id 绑到攻击者渠道 | state 加随机 nonce + 过期时间，服务端一次性消费 |
| P3-14 | `apps/myfund-web/package-lock.json` | 237 条 `resolved` 指向 `http://mirrors.tencentyun.com/...`（明文 HTTP、仅腾讯云内网可达）：其他环境 `npm ci` 直接失败或改写 lock；完整性目前只靠 `integrity` 字段 | `npm config set registry https://registry.npmjs.org && npm i --package-lock-only` 重生成 lock，镜像放 `.npmrc` 不进 lock |
| P3-15 | `script_fields.py:29-32, 49-68`、`workflow_sentinels.py:438-439` | 脚本字段发现缓存按 `scriptKey` **全局**存 `sample[:200]`，`script_library()` 把它作为 `example` 返给所有用户；`fetch_multi` 自选模式下 A 用户的自选名称/行情片段会成为 B 用户看到的"示例" | 缓存改为按 `(user_id, scriptKey)`，或只存字段类型不存样例值 |
| P3-16 | `apps/myfund-web/src/components/RechargeCheckoutModal.jsx:52-58` | 第三方收银台 `<iframe src={checkoutUrl}>` 无 `sandbox`/`allow` 限制（跨域本身隔离 DOM，主要是收银台方可发起顶层跳转/弹窗） | 加 `sandbox="allow-scripts allow-forms allow-same-origin allow-popups"`，按支付方要求最小化 |
| P3-17 | `html_report.py:200-210` | `meta_bits` 每项已 `html.escape`，拼接后又整体 `html.escape` 一次 → 元信息里出现 `&amp;amp;`、`&amp;lt;` | 去掉外层 escape |

### 6.1 专项复审提出、本轮未独立核实的项（供后续排查）

以下来自五个切面的专项复审，位置信息已给到行级，但本轮没有时间逐条复现，**不计入上文 P1/P2 统计**：

| 切面 | 位置 | 描述 |
|---|---|---|
| 工作流 | `workflow_runner.py:1599, 1670-1684` vs `agent_runtime.py:1536-1583`、`automation_runner.py:643-646` | render 阶段 `timeout_sec = deadline - now`（`deadline = now + 800`），声明的 300 s 收尾窗口被外层墙钟抹掉：主墙钟到期瞬间抛 `_AutomationAgentTimeout`，收尾轮永远跑不完，run 记 failed、无产物、token 已耗且不扣费。现有测试只断言配置透传（`test_workflow_runner.py:523, 1065`），未覆盖时序 |
| 调度 | `scheduler.py:42-62` | 熔断器全进程单计数、冷却到期不重置：一个用户持续失败的任务可让本进程所有用户的到期任务被长期跳过 |
| 调度 | `scripts_runner.py:1221, 1309` vs `:2458-2462` | 脚本/评审失败后的 LLM 修复阶段 `_agent_stage_context(run_root, task_id)` 未传 `cancel_event`，用户终止后该阶段继续消耗 token 与墙钟 |
| 调度 | `automation_runner.py:1228-1253`、`main.py:187-196` | 租约续期/释放不校验持有者；启动时清空全部 `running` 与租约（单实例可接受，代码已注明；多实例会互相清锁） |
| 调度 | `automation_runner.py:486-499, 667-673` | 超时后 daemon worker 仅 `join(grace)` 即撤 fence，factor/data_api 阶段的 httpx 协程继续跑到自然结束 |
| 计费 | `automation.py:1999`、`workflow_notifications.py:63-90`、`workflow_runner.py:1703-1714` | `fix_task_script` 调 LLM 无 `user_id`；工作流通知摘要不计费；工作流仅成功后 `charge_automation_run`，failed/取消不扣 |
| 通知 | `notify.py` 飞书/微信共享凭据模式 | 收件人 `open_id`/`recipient` 由用户渠道 `config` 提供而凭据是平台共享的：用户可借平台官方 bot 向任意 open_id 投递消息（垃圾/钓鱼面） |
| Agent | `agent_tools_ifund_mcp.py` | MCP RPC 锁覆盖整个往返（含网络等待），同一 owner 的工具调用被完全串行化 |
| Agent | `agent_runtime.py` system prompt 组装 | 用户可编辑的 persona 排在系统约束**之前**，削弱"先约束后角色"的注入防线 |
| Agent | `models.py` `GET /api/models` | 向普通用户返回 `base_url` 与 `api_key_masked`（掩码），暴露上游供应商与 key 形态 |
| 数据层 | `db.py` vs `migrations/20260910_harness_badcase_scope.sql` | `screen_badcase.record_source` 列只在手工 SQL 中出现，`init_db` 的 SQLite/MySQL DDL 未同步（P2-10 的具体实例） |
| 前端 | `index.html` / vite 配置 | 无 CSP 响应头/`<meta http-equiv>`；仓库无 ESLint 配置（`npm run lint` 缺失），`dangerouslySetInnerHTML` 只能靠人工审 |
| 前端 | `share_routes.py:112` 公共产物页 CSP | `sandbox; default-src 'none'` 未含 `frame-ancestors 'none'`（或 `X-Frame-Options`），分享页可被第三方站点 iframe 嵌入做点击劫持 |

---

## 7. 做得好的地方（值得保持）

- **产物 HTML 双层沙箱**：服务端 CSP `sandbox; default-src 'none'`（公共分享 `share_routes.py:112`，鉴权产物 `artifacts.py:412-415`）+ 前端 `<iframe sandbox="allow-same-origin">` 无 `allow-scripts`；图表页只放行两个 vendored 脚本的 sha256（`artifact_charts.py:252-263`）。
- **图表渲染契约**（`static/artifact-charts.js`）：严格 schema 校验（类型/长度/数值有限性/K 线高低约束）、`tooltip.renderMode: "richText"`、canvas 渲染——正好绕开了 echarts 这轮的 HTML tooltip XSS。
- **脚本子进程最小环境**（`scripts_runner.py:189-214, 852-862`）：白名单继承 + 黑名单覆盖 + 最后强制 `PYTHONPATH` + `MYFUND_DISABLE_DOTENV`，比多数"沙箱"实在。
- **`web_fetch`**：手动逐跳重定向、每跳都重新做内网校验（`agent_tools_web.py:429-439`）。
- **fin-data 参数契约预检**（`agent_tools.py:2716-2731`、`fin_data_param_contract.py`）：把上游 OpenAPI 当作运行期契约，是正确方向——只是 P1-1 的工作流节点和 P2-3 的缓存初值让它没完全生效。
- **双引擎适配层**（`db_engine.py`）：会话 `time_zone='+00:00'`、`PIPES_AS_CONCAT`、字面量 `%` 转义、异常类型映射到 `sqlite3.*Error` 子类，细节到位。
- **支付回调**（`payment.py`）：先 UPSERT 拿行锁再判重、`credited/duplicate` 幂等、`ex` 数字优先按 ID 解析、金额用 `Decimal` + PHP `intval` 语义对齐。
- **文件签名 QS**：Bearer 优先、签名绑定用途、不再接受 `?token=` 长期 JWT（`auth.py:280-316`）——前端遗留分支见 P2-12，后端这侧是干净的。
- **工作流哨兵**：`resolve_library_script` 双根 `is_relative_to` 防穿越（`workflow_sentinels.py:176-190`），`gate/watch` 比较走 operator 表而不是 `eval`（`:24-31, 288`），节点配置白名单字段禁止内联代码（`:56-82`）；只差 P1-5 那一处 `user_id` 钉死。
- **任务租约**：`_try_db_lease` 原子 `UPDATE … WHERE lease<=now` + `rowcount`，DB 不可用时拒绝无锁执行（`automation_runner.py:1210-1225`）；`release_task` 持锁下先释放 DB 租约防误清。

---

## 8. 建议处理顺序

> 2026-09-16 更新：以下 1–9 项已在本 PR 全部完成（处置明细见 §1.1）；顺序保留作为后续同类问题的参考。
> 尚未做、留待后续的中期项：myfund→fin-data 带 `X-Fin-Data-Token` 并在 fin-data 侧关闭 localhost 免鉴权（P1-1/P1-2 的根治）、
> `admin_adjust` 补 `ref_id`、`/watch/test` 加租约与限流、§6 的 P3 与 §6.1 待复核项。

1. **P1-6**（已在本 PR 完成）：去重限定到带 `ref_id` 的流水并加"确有重复才 DELETE"的探测——每次发版重启都在删账本，先停下来再谈其他。
2. **P1-3 + P1-5**：两个跨用户读取都是"服务端没把 `user_id` 钉死"：`apply_attachments` 剥掉用户正文标记 + 展开/编码限定到本人目录；`execute_script` 强制覆盖 `params["user_id"]`。
3. **P1-1 + P1-2 + P2-14**：工作流节点复用 `validate_fin_data_path` 且默认 GET-only；通知 webhook 复用 `public_http_url_error`，复用前先把 `_ip_blocked` 改成 `not is_global`。中期给 myfund→fin-data 加 token、fin-data 关 localhost 免鉴权。
4. **P2-12、P2-13**（前端，各几行）：删 `legacyToken` 分支；`q` 只预填不发送。这两条是纯粹的删代码。
5. **P2-3、P2-4、P2-5**（各 10 分钟级）：三处一行改动，分别恢复参数预检、修分享页 500、避免维护期锁死。
6. **P2-11**：扣费移到 job 终态写入处并覆盖 partial / 孤儿恢复两条路径，这是收入侧最直接的漏洞。
7. **P1-4、P2-2、P2-15**：版本号单语句原子分配；snapshot 不走环境变量；聊天热路径去掉每请求 schema 自检。
8. **P2-1、P2-8、P2-16**：附件解析放线程 + 去重限次；`web_fetch` 流式限长；`_dry_run_fetch` 与 `run_script` 共用子进程入口。
9. **P2-6、P2-7、P2-9、P2-10**：需要少量设计决定（加密格式、fail-closed 策略、反代核对、迁移台账），建议排进下个迭代；§6.1 的待复核项可在做 P2-10/工作流超时改造时顺带确认。

---

## 附录 A：本轮验证用到的独立复现片段

```python
# httpx 0.28.1 dot-segment 归一化（P1-1）
httpx.Request("GET", "http://fin:8000/api/../internal/x").url.raw_path   # b'/internal/x'

# Linux 单条环境变量 > 128 KiB（P2-2）
env = dict(os.environ); env["BIG"] = "x" * (140 * 1024)
subprocess.run([sys.executable, "-c", "pass"], env=env)   # OSError: [Errno 7] Argument list too long

# re.sub 字符串 repl 解释反斜杠（P2-4）
re.compile(r"<title>.*?</title>").sub(f"<title>{html.escape(r'C:\Users')}</title>", doc)
# re.error: bad escape \U at position 9

# 启动期 DELETE 清洗 admin_adjust 流水（P1-6，SQLite 临时库）
adjust_points(uid, 100, "A"); adjust_points(uid, -30, "B"); adjust_points(uid, 5, "C")
count_admin_adjust(uid)   # 3
init_db()                 # 非 reset
count_admin_adjust(uid)   # 1   （balance 仍为 75）

# 共享地址段不在黑名单内（P2-14）
ipaddress.ip_address("100.100.100.200").is_private   # False
ipaddress.ip_address("100.100.100.200").is_global    # False  -> 应改用 not is_global
```

## 附录 B：本轮未发现问题、可以不再复查的点

- `proxy.py` 全部为固定路径 + 用户输入仅进 query（与 09-01 结论一致）。
- `holdings.py` OCR 上传：大小/类型/临时文件清理完备。
- `payment.py` `ex` 按用户名解析：`username` 不可改且无删号流程，理论风险暂不成立。
- 前端 `dangerouslySetInnerHTML` 两处（`SkillsAdmin.jsx:53`、`TaskSchedulerModal.jsx:254`）输入均经 `escapeHtml`；`react-markdown` 未启用 `rehype-raw`。
- Telegram bot token 不会随 httpx 传输异常文本泄露（`str(exc)` 不含 URL，已验证）。
