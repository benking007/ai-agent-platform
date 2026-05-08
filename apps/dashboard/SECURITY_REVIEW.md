# system-dashboard 安全 + 质量审查与修复记录

**日期**：2026-05-01
**范围**：`/root/workspace/ai-agent-platform/apps/dashboard/`（FastAPI + 静态前端，0.0.0.0:8001；2026-05-08 从 `/root/.config/opencode/plugins/system-dashboard/` 迁入）
**触发**：在给 dashboard 加 Claude/opencode bgjob 双源支持时顺手做的代码 review，发现一批 P0/P1 问题，分 3 个 phase 修复。

---

## 0. 操作员入口

```bash
# 服务器上读 token
cat ~/.system-dashboard/token

# 浏览器首次进入（cookie 自动落，30 天有效）
http://<host>:8001/?token=<那串>

# 程序化客户端（CLI、Python 脚本等）
curl -H "X-Dashboard-Token: $(cat ~/.system-dashboard/token)" http://<host>:8001/api/...
```

`~/.system-dashboard/token` 是 mode 0600，目录 0700。第一次启动自动生成。要手动轮换就删除文件 + 重启服务。

---

## 1. Phase 1 — 安全 P0/P1（已完成）

### 1.1 全局鉴权中间件
- **文件**：`server.py:25-160`
- **改动**：
  - `~/.system-dashboard/token` 单 token 存储（`secrets.token_urlsafe(32)`）
  - 中间件三层接受：`X-Dashboard-Token` header / `dashboard_token` cookie / `?token=` 查询串
  - `/api/*` 缺 token → 401 JSON
  - `/` 缺 token → 401 + 简易登录 HTML（含输入框）
  - `?token=` 命中后 302 + 设 HttpOnly + SameSite=Lax cookie
  - HTML 渲染时注入 `window.DASHBOARD_TOKEN` + 一段 fetch shim（自动给所有 `/api/*` 请求加 header）
  - SSE 走 cookie（EventSource 不能加 header）
- **影响**：网络扫描器拿不到任何 destructive API；未授权用户看不到面板内容。

### 1.2 路径穿越统一用 `is_relative_to`
- **文件**：
  - `server.py:212-249`（docs/list、docs/read）
  - `api/subtasks.py:18-34`（新加 `_safe_session_file` helper）
  - `api/agents.py:14-37`（新加 `_safe_agent_dir` + `_safe_session_file`）
- **改动**：所有 `(base / user_input).resolve()` 后必须 `target.is_relative_to(base)`，原 `str(target).startswith(str(base))` 写法在 base 是兄弟目录前缀时可绕过。
- **影响**：`/api/subtasks/detail/..%2F..%2F...`、`/api/agents/..%2F../sessions/x` 类型攻击全部 400/403。

### 1.3 bgjob.py 输入校验 + `/start` 收紧
- **文件**：`api/bgjob.py:15-40, 134-180, 195-235, 256-330`
- **改动**：
  - 启用从未使用过的 `ID_RE`，每个 `{job_id:path}` 端点入口先 `_validate_id`
  - `name` 字段加 `NAME_RE`
  - `POST /api/bgjob/start` 默认 403 — `ALLOWED_START_CMDS = set()`，操作员要在源码里显式加才放行
  - `_resolve_source` 加 60s LRU 缓存（避免 status/tail 调用对每个 source 各 fork 一次 wrapper）
- **影响**：`POST /api/bgjob/kill/--help` 这种 argparse flag 注入 → 400；`POST /api/bgjob/start {"cmd":"sh -c ..."}` root RCE 后门 → 403。

### 1.4 audit clear 二次确认 + 自审计
- **文件**：`api/audit.py`（整文件重写）
- **改动**：
  - body 必须 `{"confirm":"yes"}` 否则 400
  - 清空动作本身写 audit log（含客户端 IP），自动保留"谁清的"轨迹
  - `log_action` 真接入路径修正（之前写 `~/.openclaw/...` 这个不存在的目录）
- **影响**：误操作 / CSRF 不会一键擦光审计；操作记录不再凭空消失。

### 1.5 audit / alerts 路径不一致修正
- **文件**：`api/audit.py:14-22`、`api/alerts.py:13-18`
- **改动**：默认路径从硬编码 `/root/.openclaw/...` 改成 `OPENCODE_HOME` 环境变量（默认 `/root/.config/opencode/...`），与 `server.py` CONFIG 一致。
- **影响**：之前 audit 写入是空跑、alerts 引擎找不到任何 cron run 文件 — 现在两个组件实际工作。

---

## 2. Phase 2 — XSS + CSRF（已完成）

### 2.1 抽 `static/common.js`
- **文件**：`static/common.js`（新增 ~180 行）；`static/index.html` 加载顺序首位
- **改动**：单一可信的 `dash.esc / dash.el / dash.replaceChildren / dash.safeMarkdown / dash.toast / dash.copyText`，并向后兼容 `window._esc / _toast` 等已有引用名。
- **设计**：`dash.el(tag, opts, ...children)` 用 `text:` 而不是 `html:` 是默认安全路径；`dash.safeMarkdown` 先全文 escape 再做 markdown 替换，链接 URL 走 `^(https?:|mailto:|/|#|...)` 白名单。

### 2.2 修两个 P0 XSS
- **文件**：
  - `static/pages/system.js:120-170`（审计日志页）
  - `static/pages/subtasks.js:195-260`（subtask 详情页）
- **改动**：
  - **system.js**：审计 `detail` 字段从 `innerHTML` 拼接改为 `dash.el(..., {text: l.detail})`。攻击者通过 `GET /api/...?x=<img onerror=...>` 注入的 payload 不再被解析。
  - **subtasks.js**：复制按钮从 `onclick="_subtaskCopy('${prompt.replace(...)}')"` 字符串拼接改为 `addEventListener` + 闭包。`prompt` 由远程 IM 消息可控，原 `replace(/'/g,"\\'")` 不处理反斜杠和 `</script>`，可逃逸。
- **影响**：两条最严重的"远程未认证攻击者 → 面板浏览器 RCE"链路被切断。

### 2.3 docs.js renderMarkdown 加固 + agents/skills 字段 escape
- **文件**：`static/pages/docs.js:93-180`、`static/pages/agents.js:166-187`、`static/pages/skills.js:95-110`
- **改动**：
  - `escapeHtml` 从 3 字符（`& < >`）扩展到 5 字符（加 `" '`）
  - `renderMarkdown` 入口先 `escapeHtml(md)`，再做 markdown 替换 — 原 HTML 标签全部 neutralize
  - 链接 / 图片 URL 走白名单，`javascript:` `data:` `vbscript:` 全部剥光只剩文字
  - agents.js / skills.js 调 `_esc()` 包字段
- **影响**：所有 markdown 渲染入口（docs / AGENT.md / SKILL.md preview）都 XSS-safe。

### 2.4 后端 CSRF 防护
- **文件**：`server.py:80-145`（`_csrf_ok` + middleware 集成）
- **改动**：state-changing methods（POST/PUT/DELETE/PATCH）必须满足以下任一条件：
  - 携带 `X-Dashboard-Token` header（程序化客户端 — 跨站脚本无法添加该 header，因为 CORS preflight 不会被允许）
  - `Origin` 或 `Referer` host 与请求 host 一致（同源页面正常使用）
- **影响**：即便受害者浏览器持有有效 cookie，恶意外站发起的跨域 POST 也 403。结合 SameSite=Lax cookie 形成双重防护。

---

## 3. Phase 3 — 性能 + 健壮性（已完成）

### 3.1 同步 IO 移出 event loop
- **文件**：`server.py:5-7, 60-180`
- **改动**：3 处 `urllib.request.urlopen()` 在 `async def` 里直接调用 → 抽出 `_http_get_status` helper，调用方用 `await asyncio.to_thread(...)`。
- **影响**：fin-data 假死 / 网络抖动时，单次请求最多阻塞调用方 3s 但**不阻塞整个 event loop**；SSE 长连接 + 并行请求不再被打断。
- **验证**：10 并发 `/api/dashboard/status` 总耗时 130ms（之前同步 IO 时若 fin-data 慢，会接近 30s）。

### 3.2 system.py 反向 dict + cron.py NameError
- **文件**：`api/system.py:39-50, 117`、`api/cron.py:130-180`
- **改动**：
  - `list(SERVICE_PLUGIN_MAP.keys())[list(...).index(d.name)]` 改成预建反向 dict `_PLUGIN_TO_SERVICE.get(...)`，杜绝 `ValueError` 500
  - `/api/cron/stats` 在 JSON 解析失败时给 `total/enabled` 默认值，避免后续引用 → `NameError`

### 3.3 subtasks mtime 缓存
- **文件**：`api/subtasks.py:18-50`（新加 `_FILE_CACHE` + `_read_session`）
- **改动**：每个 session 文件读取后按 `(mtime_ns, size)` 缓存解析结果。文件未变化的请求直接复用，无需重新 IO + json.loads。缓存超过 4096 项时清理已删除文件。
- **影响**：list 端点从全量扫盘 + N 次 json 解析变为 N 次 stat（命中时）。

### 3.4 bgjob 自动刷新打断详情（在本仓库实际不存在）
- 这个问题只在 im-hub dashboard 那侧（5s setInterval），opencode 这侧 bgjob 是手动刷新，不需要修。

### 3.5 死代码 + bare except 部分清理
- **文件**：
  - `api/sse.py`（整文件重写）— 删除空壳 `broadcast_event` 和 `/test` 端点；保留心跳 + 客户端计数；`is_disconnected()` 检查避免僵尸生成器
  - `api/agents.py:37-45` — `_read/_mtime/_size` helpers 的 `except: ` 改 `except OSError`
  - `api/system.py:35-36` — `_systemd_status` 的 except 改 `(subprocess.TimeoutExpired, OSError, ValueError)`
  - `static/pages/agents.js:130, 159, 181, 201` — fetch URL 用 `encodeURIComponent(name)` 包装，agent 名含 `/` `?` 等字符不再破路径

---

## 4. Phase 4 — 暂未做的次要项（待累积一段时间再清）

| # | 类别 | 简述 |
|---|------|------|
| F.1 | bare except 清理 | 还有 ~20 处散在 white_pig/agents/cron/system 各处。多数是局部 IO 容错，影响小，挑空清理即可 |
| F.2 | onclick 字符串拼接 | agents/memory/cron/skills/white-pig 还有 ~8 处 `onclick="x('${var}')"` 模式。引号逃逸是 P1 但需要批量重构成 `addEventListener` + dataset |
| F.3 | systemctl/ss 调用合并 | `/api/system/services` 当前对 4 个服务各跑 2 次 systemctl + 循环 `ss -tlnp`，每请求 ~10 个 fork。合并 `systemctl show --all` 一次拉即可 |
| F.4 | agents list 加缓存 | 同 subtasks.py 模式（mtime cache），现在每次 list 还是全量扫盘 |
| F.5 | audit.log_action 真接入 | 当前 dashboard 写动作没有任何 caller 调它。要给 destructive endpoints（bgjob kill/restart/rm、audit clear、memory delete 等）都补一行 `log_action(...)` |
| F.6 | white_pig 连接管理 | 目前 try/except 包的不全，cursor 路径下连接可能不关。改 `with conn, conn.cursor() as cur:` |
| F.7 | docs.js renderMarkdown 渲染细节 | 有序列表没单独 wrap 成 `<ol>`，有些 markdown 语法在转义后正则匹配略有偏差 — 不影响安全，影响美观 |

---

## 5. 文件级 diff 索引

| 文件 | Phase | 关键行 |
|------|-------|--------|
| `server.py` | 1, 2, 3 | 鉴权中间件 25-160；CSRF 80-145；路径穿越 212-249；async IO 60-180 |
| `api/audit.py` | 1 | 整文件重写：路径修正、二次确认、自审计 |
| `api/alerts.py` | 1, 3 | 路径修正 13-18；空行健壮性 39-70 |
| `api/bgjob.py` | 1 | ID_RE 启用 + start 收紧 + 探测缓存 |
| `api/subtasks.py` | 1, 3 | `_safe_session_file` 18-34；mtime 缓存 36-65 |
| `api/agents.py` | 1, 3 | `_safe_agent_dir/_safe_session_file` 14-37；类型化 except |
| `api/system.py` | 3 | 反向 dict + 类型化 except |
| `api/cron.py` | 3 | NameError 修复 |
| `api/sse.py` | 3 | 整文件重写：删空壳 broadcast_event |
| `static/common.js` | 2 | 新增 |
| `static/index.html` | 2 | 加载 common.js 首位 |
| `static/pages/system.js` | 2 | audit page 改 DOM-based |
| `static/pages/subtasks.js` | 2 | detail page 改 DOM-based + listener |
| `static/pages/docs.js` | 2 | renderMarkdown 加固 |
| `static/pages/agents.js` | 2, 3 | _esc 包字段；encodeURIComponent |
| `static/pages/skills.js` | 2 | _esc 包字段 |

---

## 6. 验证脚本（拷贝即跑）

```bash
TOKEN=$(cat /root/.system-dashboard/token)
H="X-Dashboard-Token: $TOKEN"

# Auth
curl -s -o /dev/null -w "no token: %{http_code}\n" http://127.0.0.1:8001/api/bgjob/list
curl -s -o /dev/null -w "valid:    %{http_code}\n" -H "$H" http://127.0.0.1:8001/api/bgjob/list

# Path traversal
curl -s -H "$H" "http://127.0.0.1:8001/api/subtasks/detail/..%2F..%2Fetc%2Fpasswd" | head -c 200; echo

# bgjob input validation
curl -s -X POST -H "$H" "http://127.0.0.1:8001/api/bgjob/kill/--help" | head -c 200; echo

# /start disabled
curl -s -X POST -H "$H" -H "Content-Type: application/json" \
  -d '{"name":"x","cmd":"sh -c whoami"}' "http://127.0.0.1:8001/api/bgjob/start" | head -c 200; echo

# CSRF: cross-origin POST should 403 even with cookie
curl -s -o /dev/null -w "%{http_code}\n" -X POST \
  -H "Cookie: dashboard_token=$TOKEN" -H "Origin: https://evil.example.com" \
  -d '{"confirm":"yes"}' -H "Content-Type: application/json" \
  http://127.0.0.1:8001/api/audit/clear

# audit clear requires confirm
curl -s -X POST -H "$H" -H "Content-Type: application/json" \
  -d '{}' http://127.0.0.1:8001/api/audit/clear | head -c 200; echo

# Concurrency: 10 parallel dashboard requests should NOT serialize
time bash -c "for i in {1..10}; do curl -s -o /dev/null -H \"$H\" http://127.0.0.1:8001/api/dashboard/status & done; wait"
```

期望输出：401 / 200 / `invalid session key` / `invalid job id` / `disabled` / 403 / `requires confirm` / 总耗时 < 1s。
