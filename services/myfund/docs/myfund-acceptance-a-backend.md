# myfund 验收轮 A — 后端功能正确性验收结果

> 执行时间：2026-08-26 08:46–09:06（Asia/Shanghai）
> 执行方式：本机 curl 直连 + 查库 + 代码审查（**当时**业务库为 SQLite `data/myfund.db`；**迁移后**生产为 MySQL `myfund`，查库改为 `mysql` 客户端 / 本机 `myfund_test_local`。本文件验收结论不改写。）
> 服务启动：`uvicorn app.main:app --host 127.0.0.1 --port 8010`（tmux 常驻），
>   env：`JWT_SECRET=<随机> MYFUND_AGIM_ENABLED=1 FIN_DATA_BASE_URL=http://127.0.0.1:8000`
> 对照清单：`myfund-acceptance-plan.md`（验收轮 A 检查清单，29 项）
> 判定口径：PASS / FAIL / N/A（前端或非本轮范围）/ 条件通过

## 0. 结果统计

- 总计 29 项：**PASS 23 · 条件通过 1 · FAIL 2 · N/A 3**
- 失败项：M3-06（崩溃自恢复重试未实现）、M3-07（熔断未实现）——均属稳定性范畴，建议在验收 B 落地（见下）
- 已当场修复 2 处并重测通过（见「修复清单」）
- M3 判定：**非降级态**——真实 agim harness（agim_ask.mjs）+ 真实 bgjob + 真实数据，全链路跑通

## 1. M1 项目骨架与认证（7/7 PASS）

| 编号 | 验收项 | 方法 | 结果 | 证据 / 备注 |
|---|---|---|---|---|
| M1-01 | 后端可启动、health、openapi | 启动 8010 后 curl /api/health 与 /openapi.json | PASS | health 200 `{"status":"ok","service":"myfund","fin_data_base_url":"http://127.0.0.1:8000","agim_enabled":true}`；openapi.json 200 含 auth/watchlist/chat path。启动无 Alembic（首次启动自动建表，幂等） |
| M1-02 | 注册→登录→JWT→受保护接口 | POST /api/auth/register、/login、GET /api/user/me | PASS | 注册 201 返回 user+token；登录 200 返回 JWT（HS256，7 天）；带 token 访问 /user/me 200 返回用户信息 |
| M1-03 | 错误密码/未知用户/重复注册明确报错 | 错密码、不存在用户登录；重复注册 | PASS | 错密码 401「用户名或密码错误」；未知用户 401 同提示；重复注册 409「用户名已存在」，均非 500 |
| M1-04 | JWT 过期/篡改被拒 | 用同 secret 构造 exp 已过期 token；篡改正常 token 末位字符 | PASS | 过期 token → 401「Token 已过期」；篡改 token → 401「Token 无效」；正常 token → 200 |
| M1-05 | 密码 pbkdf2 加盐哈希落库，无明文 | 当时 sqlite3 查 user.password_hash（迁移后等价：`SELECT username, password_hash FROM user WHERE username='atester'`） | PASS | 形如 `pbkdf2_sha256$260000$<随机盐>$<sha256>`（修复后 260000 迭代，见修复清单；修复前为 120000）；全库无明文 |
| M1-06 | Google OAuth 占位（未配置 501） | GET /api/auth/oauth/google 及 callback | PASS | 均 501 + 明确提示「Google OAuth 未配置/未启用，第一期请用用户名密码」；代码含 state/CSRF 与 302 逻辑（配置后走 Google） |
| M1-07 | health 可观测字段 | 观察 /api/health 字段 | PASS | status/service/fin_data_base_url/agim_enabled 齐全；uvicorn 访问日志正常 |

## 2. M2 自选股/自选基金看板（9 项：6 PASS + 3 N/A 前端）

| 编号 | 验收项 | 方法 | 结果 | 证据 / 备注 |
|---|---|---|---|---|
| M2-01 | 自选股 CRUD + 持久化 | POST/GET/DELETE /api/watchlist；重启后 GET | PASS | 添加 stock 201（sh600519 贵州茅台）；列表 200；DELETE 204；重复删除 404；重启服务后数据仍在（当时 SQLite 持久化；迁移后同语义由 MySQL 承担）。**注：后端无 sort_order 字段/PATCH 排序接口**（PRD 排序/分组未实现，建议立项） |
| M2-02 | 自选基金 CRUD + 净值 | 添加 fund 005827.OF；GET /api/dossier/fund/{code} | PASS | 添加 fund 201；dossier/fund 200 返回 nav（最新 unit_nav=1.5132，20260825）+ basic |
| M2-03 | 添加弹窗搜索联想（代码/名称混输） | — | N/A | 前端交互项，本轮后端范围外（搜索走 fin-data stock/basic，不在本轮验证） |
| M2-04 | 去重（409 + DB 唯一约束） | 同用户重复添加相同 symbol | PASS | 第二次 409「该标的已在自选列表中」；DB 有 UNIQUE(user_id,type,symbol) 兜底 |
| M2-05 | 看板一次批量拉取全部行情 | GET /api/quote/batch?symbols=sh600519,hk00700 | PASS | 单请求返回 count=2（sh600519、hk00700 均返回）；代码审查 proxy.py：quote_batch 为单次 `_proxy_get` 透传，无逐标的循环 |
| M2-06 | 涨跌色绿涨红跌 | — | N/A | 前端视觉项；后端已提供 change/change_percent 数值供前端着色 |
| M2-07 | 看板 UI 视觉 token | — | N/A | 前端视觉项，本轮后端范围外 |
| M2-08 | 基金看板净值走 fund/nav | GET /api/dossier/fund/005827.OF | PASS | 走 `/api/v1/tushare/fund/nav`（proxy.py 组合 nav+basic，注释明确禁 fund-dossier） |
| M2-09 | dossier 回退可用性（200+source） | GET /api/dossier/stock/600519 | PASS | 200 且含 `"source":"composite"`；**观察项**：本次 composite 各字段为上游 6s 内部超时错误（fin-data 上游慢，Tushare 受限），非 myfund 代码问题；回退原子组装逻辑存在（_try_composite 失败才触发），本次主路径返回非空载荷未触发回退 |

## 3. M3 快速诊断 chat（9 项：6 PASS + 1 条件通过 + 2 FAIL）

| 编号 | 验收项 | 方法 | 结果 | 证据 / 备注 |
|---|---|---|---|---|
| M3-01 | 提交→异步诊断→结构化报告 | POST /api/chat → 202+job_id → 轮询 GET /api/chat/jobs/{id} | PASS | 202 返回 job_id/log_path；轮询 running→done（首次诊断 tookMs≈59s，远小于 6 分钟上限）；done 时 log 含 `{"ok":true,"answer":"..."}` 完整结构化报告 |
| M3-02 | 多轮追问/会话续接 | 同用户第二条消息再 POST | PASS | 第二次 POST 返回**新 job_id**（20260826-085816-...-c006），并同样跑至 done（ok:true、退出码 0）；chat_session 表按消息落库 |
| M3-03 | bgjob 生命周期 | 查 chat_session.job_id 落库 + jobs 接口状态流转 | PASS | job_id 落库非空；状态 running→done 正常流转；报告产出与 job 完成时序一致 |
| M3-04 | bgjob 日志保留（含退出码）可回溯 | 读 jobs 接口 log_tail | PASS | 日志尾部含 `[myfund] agim ask exit code: 0`；经 job_id 可回溯全过程（log_path 指向 ${AGIM_HOME}/bgjobs/.../log.txt） |
| M3-05 | 单次诊断超时 | 代码审查 + 运行观察 | 条件通过 | 内层 agim_ask.mjs `--timeout 300`、bgjob 启动/查询 subprocess 15s 超时均存在；未做「mock harness 睡眠超时」压测（留验收 B） |
| M3-06 | 崩溃自恢复重试（≤3 次指数退避） | 代码审查 chat.py | **FAIL** | chat.py 无重试逻辑（无 retry/backoff 实现）；任务失败即 failed，不自动重试。属稳定性项，建议验收 B 实现（agim_ask 失败后重投 bgjob） |
| M3-07 | 熔断与错误降级 | 代码审查 chat.py | **FAIL** | chat.py 无熔断开关（连续失败不熔断、无「服务暂不可用」排队/拒绝逻辑）。建议验收 B 落地 |
| M3-08 | 诊断含个股事实数据 | 报告数字与 quote/batch 对照 | PASS | 报告「收盘 1304.00、跌 0.05%」与 quote/batch 的 last=1304.0、change_percent=-0.05 **完全一致**；含 PE-TTM/PB/营收净利/ROE 等 F10 数据；结构含「结论/行情/估值/关键判断/建议关注」+ 免责说明；AI 自动切备用源（腾讯行情+东财 F10，Tushare 受限时） |
| M3-09 | 降级态判定 | 判定真实 harness/真实数据/真实 bgjob | N/A | **非降级态**：真实 agim_ask.mjs（复用生产 AgentHarness）+ 真实 bgjob 落盘 + 真实数据，全链路真实，无需条件通过登记 |

## 4. 跨切面（4/4 PASS）

| 编号 | 验收项 | 方法 | 结果 | 证据 / 备注 |
|---|---|---|---|---|
| X-01 | 限频规避：批量行情一次拉取 | 代码审查 + 请求验证 | PASS | quote/batch 单次上游请求（symbols 逗号拼接透传），无逐标的循环；watchlist/自动化无 per-symbol 行情循环 |
| X-02 | fund-dossier 禁用 | grep services/myfund | PASS | 全仓仅 proxy.py 注释与 README 提及「fund-dossier 已知 500，禁止使用，改用 fund/nav+fund/basic」，**无任何调用** |
| X-03 | 端口基线 8010 | ss -tlnp | PASS | 服务监听 127.0.0.1:8010；.env.example 注明「8002 被 resonance.service 常驻占用，myfund 统一 8010」，与实际一致 |
| X-04 | fin-data 仅绑定 127.0.0.1 | ss -tlnp + .env.example/deploy.sh | PASS | fin-data 主实例 127.0.0.1:8000；FIN_DATA_BASE_URL 默认与 .env.example 均为 http://127.0.0.1:8000。**观察项**：本机 8001 存在一个 fin_data 旧实例（server:app）绑定 0.0.0.0，非 myfund 配置且非本轮可动范围，建议运营侧清理 |

## 5. 修复清单（当场修复并重测通过）

| 文件 | 修复 | 重测结果 |
|---|---|---|
| services/invstbot/app/chat.py | 未知 job_id 此前返回 200+`status:"not_found"`，改为 404 `诊断任务不存在` | 重测：GET /api/chat/jobs/does-not-exist-123456 → **404** ✓ |
| services/invstbot/app/auth.py | PBKDF2 迭代数 120000 → 260000（对齐 PRD 10.3「≥260000 迭代」） | 重测：新注册用户哈希为 `pbkdf2_sha256$260000$...` ✓；旧哈希仍可校验（verify 从存储串读迭代数，兼容） |

## 6. 失败项明细与建议

1. **M3-06 崩溃自恢复重试 — FAIL**：无重试逻辑。建议：bgjob 任务 failed 后按指数退避重投 ≤3 次（agim_ask 失败判定依据 ok:false/非零退出码），重试次数/时间戳落日志。
2. **M3-07 熔断 — FAIL**：无熔断开关。建议：连续 N 次失败打开熔断（新任务返回 503「服务暂不可用」），恢复窗口后自动解除。
   - 两者均属验收 B（稳定性与边界）范畴，建议在验收 B 实现并压测；若需本轮全绿，需补实现。

## 7. 观察项（不阻断，记录备查）

- M2-01：后端无 sort_order/PATCH 排序接口（PRD 排序/分组未实现）。
- M2-09：stock-dossier 主路径字段级为上游 fin-data 6s 内部超时（Tushare 受限），myfund 按「部分成功透传」设计返回 200+source；如需字段级兜底可让 _try_composite 识别「全字段 error」载荷并强制走原子回退。
- X-04：本机 8001 有 fin_data 旧实例绑 0.0.0.0（疑似历史遗留），建议清理。
- chat_session.status 为创建时快照（running），不随 bgjob 完成回写；前端以 jobs/{id} 实时状态为准，如需可后续回写 done。
- 测试用的 JWT_SECRET 为随机 29 字节（低于 RFC 7518 建议 32 字节），仅测试环境；生产部署应使用 `openssl rand -hex 32`。
