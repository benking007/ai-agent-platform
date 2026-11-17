# myfund 深度代码审查（2026-09-01）

> 范围：`services/invstbot` 后端（FastAPI + MySQL/SQLite 双引擎 + 进程内 agent/调度）。
> 方法：对照架构文档阅读入口与核心模块，交叉核对 auth / DB / 估算 / 自动化 / chat-agent / 通知 / 脚本沙箱。
> 本轮已随审查落地 4 项 P0/P1 修复（见 §8）；其余项按优先级列出，不在本次改动内。

---

## 0. 结论摘要

myfund 是一套完整的个人投研后端：认证、自选行情、九类净值估算、chat harness、自动化任务包、多通道通知。**安全基线整体不错**（JWT 启动门禁、生产库名硬闸、路径穿越防护、chat/artifacts 归属校验、web_fetch SSRF 检查、SQL 参数化、密码 PBKDF2）。

当前最严重的问题集中在三类：

1. **认证逻辑缺陷**（邮箱验证码未比对）——可在发码窗口内任意码完成注册 / 验证码登录 / 重置密码。
2. **Agent 本地读文件面过宽**——用户原文里的 `[图片附件：绝对路径]` 会被 vision 编码上传。
3. **任务脚本「沙箱」名存实亡**——`task.json` 的 `env` 可覆盖 `PYTHONPATH`；LLM fix-script 可改写将要执行的 Python。

其余为并发/锁、积分竞态、估算口径、调度状态机与运维闸门类风险。单进程假设贯穿全局（内存锁、验证码、熔断），与文档一致；一旦多实例部署会系统性失效。

---

## 1. 系统画像（审查口径）

```
浏览器 SPA
  → Caddy :443
    → FastAPI 127.0.0.1:8010（单 uvicorn + lifespan 内 scheduler 30s tick）
        ├─ fin-data :8000
        ├─ iFund :8003
        ├─ MySQL `myfund`（24 表，默认引擎）
        └─ data/workspaces|jobs|tasks/{id}
```

- 无独立 worker 队列；chat / 构建 / 行情刷新均 `asyncio.create_task`。
- 工具面：静态约 36 个 + user_data MCP + iFund MCP。
- 业务代码写 sqlite3 风格 SQL，由 `adapt_sql()` 运行时翻译到 MySQL。

---

## 2. 做得好的地方

| 领域 | 实践 |
|------|------|
| 启动门禁 | 拒绝空/弱 `JWT_SECRET`；生产拒绝 `WORKERS>1`；远程生产库名未放行则 import 即崩 |
| 密码 / JWT | PBKDF2-SHA256 260k + `compare_digest`；JWT 限定 HS256 |
| OAuth | Google `state` 一次性；JWT 不进 302，改一次性 code exchange |
| 路径穿越 | artifacts / uploads / package_view / guides 均 `resolve` + 目录 containment |
| IDOR（HTTP 层） | chat job/session、automation、watchlist、artifacts 普遍 `user_id` 双谓词 |
| Agent | 用户数据 MCP 不信任模型传入的 `user_id`；`web_fetch` 禁内网 + DNS 后再查 IP |
| Agent 循环 | 同参去重、loop_guard 软收尾再硬停、上下文压缩与 1M 上限 |
| 数据容错 | 估算全异常兜底 empty；`_num()` 拒绝空串/非有限数；业务连接禁 `MULTI_STATEMENTS` |
| lastrowid | 只用本次 cursor，不用连接级 `insert_id()`（已有测试覆盖） |
| 测试 TRUNCATE | `_assert_reset_target_is_test_db` 防误清生产库 |

---

## 3. P0 / 高危

### P0-1 邮箱验证码从未与用户提交的 `code` 比对（鉴权绕过）

- **位置**：`app/auth.py` `_consume_email_code`；调用点 `register_verify` / `login_code_verify` / `reset_password`
- **问题**：函数只检查「该邮箱是否有未过期、purpose 匹配的条目」，**不比较 `body.code`**。图形验证码（`_verify_captcha`）是正确的 `compare_digest` 对照。
- **触发**：攻击者对目标邮箱触发发码（注册需图形码；登录/重置需图形码 + 邮箱已注册），5 分钟内对 verify/reset 传任意 6–8 位 `code` 即可建号、拿 JWT 或改密。
- **本轮修复**：改为 `secrets.compare_digest` 比对；错误码不焚条目（可重试）；三处调用传入 `body.code`。补了错误码拒绝 + 正确码仍可用的回归。

### P0-2 Vision 可编码任意本地可读图片

- **位置**：`app/agent_runtime.py` `extract_image_paths` → `_encode_image_part`；`app/chat.py` 从用户原文抽路径
- **问题**：`apply_attachments()` 会把合法上传写成 `[图片附件：绝对路径]`，但用户也可在 `message` 里手写同一标记指向 `/etc`、workspace、他人目录。服务端 `read_bytes` + base64 送入 vision。
- **触发**：已登录用户 POST `/api/chat`，正文含 `[图片附件：<主机可读图片路径>]`。
- **本轮修复**：编码前 `resolve()` 并要求落在 `UPLOAD_DIR` 下；目录外路径只打日志、不读盘。合法上传测试改为写入上传根。

### P0-3 任务脚本 `env` 可覆盖 `PYTHONPATH` / 动态链接搜索路径

- **位置**：`app/scripts_runner.py` `run_script`
- **问题**：先写服务 `PYTHONPATH`，再 `env.update(extra_env)`。`task.json` 的 `args.env`（或 fix-script 改包）可注入 `PYTHONPATH` / `LD_PRELOAD`，子进程按攻击者模块启动。
- **本轮修复**：丢掉加载器相关键；**最后**再强制 `PYTHONPATH=SERVICE_DIR:app`。

### P0-4（未改，架构）LLM「按预警修复脚本」= 租户内任意代码执行

- **位置**：`app/scripts_runner.py` `fix_task_script`
- **问题**：模型输出直接写回 `scripts/*.py`，下次调度 `subprocess` 执行。与「tasksdk 白名单、禁裸网络」的叙事冲突。
- **建议**：写回前 `py_compile` + AST 限制 import；或只允许改模板函数体并人工 diff；高危操作二次确认。

### P0-5（未改，部署）任务锁仅进程内 `_running`

- **位置**：`app/automation_runner.py` `try_acquire_task`
- **问题**：两实例可同时跑同一 `task_id`，重复扣点、重复推送。文档要求单 worker，但无 DB 抢锁兜底。
- **建议**：`UPDATE ... WHERE status != 'running'` 或租约行 + TTL，与 `settle_stale_runs` 对齐。

---

## 4. P1 / 中危（建议近期处理）

### 认证与会话

| ID | 位置 | 问题 | 建议 |
|----|------|------|------|
| P1-1 | `config.py` `ALLOW_LEGACY_REGISTER` 默认 True | 仅 username 即可建号拿 JWT，无邮箱验证 | 生产默认 False |
| P1-2 | `register_verify` | `register_token` 可选；省略则不校验 | 强制必填 + `compare_digest` |
| P1-3 | `login()` | 图形码可选；仅按邮箱 8 次/5 分钟，无 IP 限流 | 生产强制 captcha；IP+账号组合限流 |
| P1-4 | `login_code` / `forgot` | 未注册 404 vs 已注册 200，可枚举邮箱 | 统一 200 文案 |
| P1-5 | `PATCH /api/user/profile` | 可直接改 email，无新旧邮箱验证 | 独立 verify 流程 |
| P1-6 | Google OAuth | 未校验 `email_verified` | 要求 verified |
| P1-7 | `get_file_user` | 支持 `?token=` 完整 JWT | 弃用，仅短时签名 QS |
| P1-8 | `make_signed_file_qs` | 签名不含 path/purpose，avatar QS 可复用到 artifacts | payload 绑定 path |
| P1-9 | JWT 7 天、无 version | 改密后旧 token 仍有效 | `token_version` 或 refresh + 吊销 |

### 数据层与积分

| ID | 位置 | 问题 | 建议 |
|----|------|------|------|
| P1-10 | `db.py` `_mysql_add_column_if_missing` | **`logger` 未定义**，无 ALTER 权限时 `NameError` | **本轮已补** `logging.getLogger` |
| P1-11 | `points._grant_signup_with_conn` | SELECT 再 UPDATE 再 INSERT，并发可双倍赠点 | 先幂等 INSERT 流水，`rowcount>0` 再加余额 |
| P1-12 | `consume_points` | `ref_id IS NULL` 时 MySQL UNIQUE 允许多行；允许余额变负 | 强制 ref_id；启动时冻结额度 |
| P1-13 | `db_engine._Pool` | `maxsize=8` 只限队列，池空则继续 `_new()` | Semaphore 硬顶 |
| P1-14 | `schema_mysql` vs SQLite | 无「每用户唯一默认分组」；`automation_run.status` SQLite 无 `silent` | 对齐约束 / 文档化回滚限制 |
| P1-15 | `chat_job` 表 | 无 `user_id`，隔离全靠应用层 JOIN | 加列或强制 JOIN |
| P1-16 | `append_prompt_entry` | `UPDATE ... WHERE id=?` 无 `user_id` | SQL 加 `AND user_id=?` |
| P1-17 | `config` 生产库闸 | 仅拦截 `myfund`/`fin-data`/`fin_data`；`127.0.0.1` 隧道可绕过 | 非 `*_test*` 一律显式放行 |

### Agent / Chat

| ID | 位置 | 问题 | 建议 |
|----|------|------|------|
| P1-18 | `chat.py` `max_iter=100` | 无墙钟总超时（自动化有 180s） | 可配超时 + 降低默认 iter |
| P1-19 | MCP RPC | 多协程共写同一 stdio，无 call lock | `asyncio.Lock` 或每请求进程 |
| P1-20 | `run_deep_research` | 3 个子 agent 并行，瞬时放大 fin-data/LLM | Semaphore + 工具白名单 |
| P1-21 | 积分 | 仅入口 `balance>0`，运行中可透支 | 冻结或按轮扣、见底中止 |
| P1-22 | 每用户并发 job | 可连续 POST 多个 202 长协程 | 计数 + 429 |
| P1-23 | job log | 完整 prompt（附件绝对路径、续投摘要）落盘 | 脱敏 / 截断 |

### 行情 / 估算 / 自动化

| ID | 位置 | 问题 | 建议 |
|----|------|------|------|
| P1-24 | `quote_cache` | 全局 `symbol` PK，刷新覆盖他人 `item_id`/名称 | 去掉 item_id 或改为共享行情表 |
| P1-25 | QDII `w_fx=1.0` | 整段汇率计入估算，系统性偏差 | 按仓位上限 0.1–0.3 |
| P1-26 | `maybe_write_estimate_error` | 官方净值日仍写盘中估算 vs 日涨跌，污染 bias | 仅收盘后或对 T-1 估算 |
| P1-27 | `_now_time()` | 用服务器本地时，黄金 15:30/夜盘与 `_CN_TZ` 不一致 | 统一 `datetime.now(_CN_TZ)` |
| P1-28 | `confirm_run` | `task_id is None` 时 `int(None)` → 500 | **本轮已跳过** `append_prompt_entry` |
| P1-29 | `notify.resolve_channel` | 指定通道缺失则静默降级到邮件等 | 显式失败或返回 missing |
| P1-30 | interval 任务重启 | `last_run_at=NULL` 立即全部 due | 启动冷静期 |
| P1-31 | `model.api_key` | 无 `MYFUND_KEY_ENC_KEY` 时明文落库 | 生产强制加密口令 |

---

## 5. P2 / 低危（择期）

- 密码策略 ≥6 位、无复杂度（PRD 写 ≥8 + 字母数字）。
- 上传/头像只认扩展名与 Content-Type，缺 magic byte。
- `agents_files.py` 路径校验弱于 `guides_files.py`。
- `POST /api/chat` 响应含服务器 `log_path`。
- `/api/health` 在 `DEBUG=1` 暴露内部 URL。
- 飞书 OAuth state 截断为 16 hex（64 bit）。
- 文件签名密钥在 secret 皆空时回退 `myfund-file-sig`。
- 管理员改角色无自我保护、无审计日志。
- 应用层无 CORSMiddleware（若网关未配则需补）。
- `_52W_CACHE` / `_TD_CLOSE_CACHE` / `_log_buffers` 无容量上限。
- `latest_trade_date` 实例 memo 跨日不失效。
- `holdings_age_days` 缺日期时默认 60 天。
- `equity`/`fof` 未传 `as_of`，持仓老化相对「今天」而非交易日。
- WeChat iLink 轮询 `except: pass`。
- `session_store` 全进程一把写锁。
- `ensure_default_group` 并发双 INSERT 可能 IntegrityError。

---

## 6. 架构风险（横切）

1. **单进程不变量**：验证码、OAuth state、`_running`、`_charged_jobs`、熔断、行情刷新去重全部在内存。文档已拒绝多 worker；DEBUG 下仅 warning——应改为一律拒绝。
2. **双轨自动化**：有/无 `task.json` 两套状态机（silent/warning/success vs LLM 轨），扣点与通知路径不同，回归成本高。
3. **锁三源**：内存 `_running`、DB `automation_run.status`、API `executing`（6h 窗口）语义不一致。
4. **时区锚点不统一**：UTC / 服务器 local / `_CN_TZ` / iFund 交易日 / 硬编码 2026 假期混用。
5. **通知决策链不透明**：任务指定 → 默认 → 优先级；失败只写 outbox + 日志，用户无感知。
6. **channels 双栈**：legacy `message_channel` 与 `notification_*` 并存。
7. **`adapt_sql` 覆盖面**：部分唯一索引、CHECK 变更、`executemany` 死锁不重试、1205 lock wait 不重试。生产 schema 变更必须走 DBA 脚本（账号无 ALTER）——自动补列失败只告警，易静默漂移。

---

## 7. 九类估算策略要点

| 策略 | 主要风险 |
|------|----------|
| etf_linkage | ETF 行情失败直接 empty；0.95 系数硬编码 |
| passive | 联接/非联接权重靠名称 heuristic |
| enhanced | `r_top` 缺失仍用 `r_index` |
| sector | `market_adj` 依赖双行情同时有值 |
| equity | bias 依赖误差表写入时机（P1-26）；`as_of` 未传入 |
| gold | AUTD 夜盘/15:30 依赖服务器本地时 |
| qdii | FX 权重 1.0（P1-25） |
| fof | depth≥2 停递归；子基金过滤易漏 |
| bond/money | 启发式；money 用年化/365 合理 |
| none | 分类失败终局 |

---

## 8. 本轮已落地的修复

### 第一轮（P0 / 局部 P1）

| 项 | 改动 |
|----|------|
| P0-1 | `_consume_email_code(email, purpose, code)` 常数时间比对；错码不消耗 |
| P0-2 | `_encode_image_part` 仅允许 `UPLOAD_DIR` 内文件 |
| P0-3 | `_sanitize_script_env` + 强制服务 `PYTHONPATH` |
| P0-4 | `validate_fixed_script`：AST + 白名单 import；写回前校验 |
| P0-5 | `automation_task.exec_lease_until` DB 租约 + 内存锁 |
| P1-10 | `db.py` 补 `logger` |
| P1-28 | `confirm_run` 在 `task_id is None` 时不 `append_prompt_entry` |

### 第二轮（审查报告剩余 P1 / P2）

| 项 | 改动 |
|----|------|
| P1-1～9 / P1-31 | legacy 注册默认关、register_token 必填、生产 captcha+IP 限流、邮箱防枚举、改邮独立验证、Google `email_verified`、弃用 `?token=`、签名绑 purpose、JWT `token_version`、生产强制 `KEY_ENC_KEY` |
| P1-11 | 赠点先幂等 INSERT 流水，`rowcount>0` 再加余额 |
| P1-12 | `consume_points` 强制 `ref_id`；余额用 CASE 钳到 0 |
| P1-13 | 连接池 `_created` 硬顶 `maxsize`，满则等待 / 超时 |
| P1-14 | `ensure_default_group` 捕获 IntegrityError 后重查（不用错误 UNIQUE） |
| P1-15 | `chat_job.user_id` 写入并在 GET 校验归属 |
| P1-16 | `append_prompt_entry` 可选 `AND user_id=?` |
| P1-17 | 生产库闸扩展；多 worker 一律拒绝 |
| P1-18 | `CHAT_MAX_ITER` + `asyncio.wait_for(CHAT_AGENT_TIMEOUT_SEC)` |
| P1-19 | MCP RPC 独立 `asyncio.Lock` |
| P1-20 | `run_deep_research` 子 agent Semaphore(2) |
| P1-21 | agent 每轮检查余额，见底 `points` 中止 |
| P1-22 | 每用户 `CHAT_MAX_CONCURRENT_JOBS`，超限 429 |
| P1-23 | job log prompt 脱敏截断；`POST /api/chat` 不再返回 `log_path` |
| P1-24 | `quote_cache` 冲突不再覆盖他人 `item_id` |
| P1-25 | QDII `w_fx` 上限 0.25 |
| P1-26 | 盘中同日估算不写误差表；收盘后或 T-1 才写 |
| P1-27 | `_now_time()` 使用 `_CN_TZ` |
| P1-29 | 指定渠道缺失返回 `task_channel_missing`，不静默降级 |
| P1-30 | interval 且 `last_run_at=NULL` 启动冷静期（60s 或 `created_at+interval`） |
| P2 | 上传/头像 magic byte；`agents_files` 路径校验；health 不再暴露内部 URL；飞书 OAuth 完整 HMAC；CORSMiddleware；缓存 LRU；交易日 memo 按日失效；未知持仓日返回 None；equity/fof 传 `as_of`；iLink 轮询打日志；session 分锁；管理员禁止自我降权/禁用且至少留一名 admin |

架构横切项（双轨自动化、channels 双栈、`adapt_sql` 全覆盖）未做整架构重写。

---

## 10. 测试与门禁观察

文档基线：`./run_tests.sh` 约 57 模块；`verify.sh --python-only` 以 ruff E/F 为准，`ruff format` 为存量债不挡门禁。

本轮修复配套用例覆盖 P0-1 / P0-2 / P0-3 / P1-28。下列高风险仍缺回归：多租户 `quote_cache`、多进程任务锁、估算误差写入时机、黄金时区。
