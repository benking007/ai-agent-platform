# fin-data 安全 + 质量审查与修复记录

**起点 commit**：`b400aaf`（fix(tushare)）
**完成 commit**：`ff066ee`（phase 2）
**仓库**：https://github.com/benking007/fin-data

---

## 0. 操作员入口

```bash
# 服务器上读 token
sudo cat /root/.fin-data/token

# 浏览器外网入口（cookie 自动落，30 天有效）
http://<host>:8000/?token=<那串>

# 程序化客户端（CLI / Python 脚本 / 远程 agent）
curl -H "X-Fin-Data-Token: $(sudo cat /root/.fin-data/token)" \
  http://<host>:8000/api/v1/sources

# 本机 skill / agent / 调试 — 直接走 localhost，免 token
curl http://localhost:8000/api/v1/sources

# cron 写操作 — token + 第二层管理密码
curl -H "X-Fin-Data-Token: $(sudo cat /root/.fin-data/token)" \
     -H "X-Admin-Password: $FIN_DATA_ADMIN_PASSWORD" \
     -X POST http://<host>:8000/api/v1/cron/tasks ...
```

token 文件：`~/.fin-data/token`（mode 0600，root only），首次启动自动生成。
轮换：删除该文件 + `systemctl restart fin-data`。

---

## 1. Phase 1 — 安全 P0/P1（已完成 · `b31c877` + `68bbf51`）

### 1.1 Token 鉴权中间件（localhost 旁路）
- **文件**：`query_api.py:140-220`
- **设计要点**：
  - `~/.fin-data/token` 单 token，`secrets.token_urlsafe(32)`，0600 文件 + 0700 目录
  - 三层入口接受：`X-Fin-Data-Token` header / `fin_data_token` cookie（HttpOnly + SameSite=Lax）/ `?token=` 查询串
  - **`request.client.host ∈ {127.0.0.1, ::1, localhost}` 直接放行** — 本机 skill / agent / 调试无感
  - `?token=xxx` 命中后 302 + 设 cookie，URL 自动清理为干净路径
  - `/static/*` 公开（CSS/JS 不藏 token）
- **影响**：网络扫描器拿不到任何 API 数据；外网用户必须知道 token。
- **反代提醒**：未来加 nginx/caddy 时，要么禁用 localhost 旁路、要么让反代通过 `ProxyHeaders` 中间件传 X-Real-IP（否则反代本身的 IP 会是 127.0.0.1 反而免 token）。

### 1.2 HTML 注入 token + fetch shim
- **文件**：`query_api.py:565-600`（`serve_index`）
- **改动**：
  - 仅服务 `new_index.html`（legacy 入口已删，见 1.7）
  - 注入 `<script>window.FIN_DATA_TOKEN=...</script>` + monkey-patch `window.fetch`：所有命中 `/api/*` 或 `/flash*` 的请求自动加 `X-Fin-Data-Token` header
  - 不需要改任何 `page_*.js`（fetch shim 全局接管）

### 1.3 登录页脱敏（hotfix `68bbf51`）
- **文件**：`query_api.py:_LOGIN_HTML`
- **背景**：第一版登录页写了"本机 skill 走 localhost:8000 时无需 token"+"令牌位于 ~/.fin-data/token"，等于把 SSRF 攻击的关键情报送给未授权访问者
- **现在**：只有标题"Authentication required" + 一个 token 输入框，零架构信息

### 1.4 sentiment 报告下载路径穿越
- **文件**：`sentiment_routes.py:155-170`（`/api/v1/sentiment/report/download/{filename}`）
- **改动**：
  - `(output_dir / filename).resolve()` 后用 `is_relative_to(output_dir)` 校验
  - `.html` 后缀白名单
  - 之前仅 `os.path.exists` → `..%2F..%2Fetc%2Fpasswd` 类输入可读任意 root 文件

### 1.5 全局 + 4 个 router 异常脱敏
- **新文件**：`_error_utils.py`
  - `safe_error(error_code, exc, status=500)` → 返回 `{error, trace_id}`，不带原始 exception 字符串
  - `FIN_DATA_DEV=1` 时附加 detail（仅供本地排错）
  - 所有调用都打 `logger.error("[trace=%s] ...")`，运营者可 grep
- **改动文件**：
  - `query_api.py` 全局 exception handler
  - `strategy_routes.py`（7 处）
  - `paper_trade_routes.py`（2 处 POST 写）
  - `decision_routes.py`（2 处）
  - `sentiment_routes.py`（refresh 端点）
- **未改**：`api_routes.py` 还有 16 处 `str(e)` — 留 phase 2 处理

### 1.6 前端 P0 XSS
- **page_strategy.js `best_tier` render**：旧实现返回 `'<span class="tier-' + v + '">' + v + '</span>'`，外层 wrapper 看到字符串含 `<` 后 `span.innerHTML = html` 直接注入。**任何写入 best_tier 字段的路径污染 → stored XSS**。
  - 现在 render 直接返回 DOM 节点；class 走 `^[A-Za-z0-9_-]{1,16}$` 白名单，超出退化为纯文本
  - runStrategy 里"含 `<` 就 innerHTML"的 wrapper 一并删掉
- **page_dashboard.js `download_url` 协议白名单**：`window.open(info.download_url)` 加 `^(https?:|\/)/i` 校验；`javascript:` `data:` 等被剥光只剩 alert 提示

### 1.7 删除 legacy 前端
- 删除 7 个文件：
  - `static/index.html`（405 行）
  - `static/app.js`（1712 行，独立 XSS 灾区）
  - `static/style.css`（648 行）
  - `static/industry_leaders_snippet.{js,css}`
  - `static/paper_trade_snippet.{js,css}`（已是孤儿，且依赖未定义的 escapeHtml）
- 删除 `/legacy` 路由
- `new_index.html` 升为唯一 `/`

---

## 2. Phase 2 — 配置 + DoS + 异常 + 死代码（已完成 · `ff066ee`）

### 2.1 CORS middleware 显式配置
- **文件**：`query_api.py:131-165`
- **改动**：
  - 默认无 `allow_origins`（浏览器 SOP 保护）
  - 运维通过 `FIN_DATA_CORS_ORIGINS=https://a.example,https://b.example` 显式声明
  - **`*` 通配符在启动时直接 `RuntimeError`**，永远拒绝 `*` + credentials 的经典 foot-gun
- **原状**：完全没有 CORSMiddleware，靠浏览器 SOP；将来有人加 `allow_origins=["*"]` + cookie credentials 即崩

### 2.2 api_routes.py 16 处异常脱敏（合并 P1.5 范围）
- **文件**：`api_routes.py`（重写）
- **改动**：
  - 所有 `Exception` 路径走 `safe_error("query_failed", e)`
  - `TushareSkillUnavailable` 走 `safe_error("tushare_unavailable", e, status=503)`
  - `KeyError` 转专用 `_source_not_found(source_id)` —— 只回客户端原本就知道的 source_id，不外泄内部 dict 内容
  - `ValueError`（来自 db.py 新加的窗口校验）转 400 `invalid_request` + 简短 message

### 2.3 db 查询限流（DoS 防护）
- **文件**：`db.py:16-43`（新加常量 + helper）
- **常量**：
  ```python
  MAX_FLASH_PER_DAY     = 5000     # production ~1k；5x 冗余
  MAX_FLASH_RANGE_DAYS  = 180      # 跨年请求一律拒
  MAX_FLASH_RANGE_ROWS  = 50000    # 双重防御：万一窗口校验绕过仍封顶
  MAX_SEARCH_LIMIT      = 1000     # caller 传更大也截断
  ```
- **`_check_date_window(start, end, max_days=180)`** → ValueError，由 `/flash` 端点转 400
- 改动函数：`list_by_date`、`list_by_date_range`、`list_premarket`、`search`
- **影响**：跨年 `/flash?start=2025-01-01&end=2026-01-01` → 400 `date range too wide: 365 days > 180 limit`，不再可拉百万行

### 2.4 cron_routes.py 死代码删除
- **文件**：`cron_routes.py`（156 → 50 行）
- **背景**：原文件定义了一整套 `router = APIRouter(prefix="/api/v1/cron")` + 11 个 `@router.*` 装饰器。但 query_api.py **从未** `app.include_router(cron_routes.router)` —— 历史上发现某 router 挂载导致 404 的 bug 后改成在 `_register_cron_routes()` 里内联注册。死 router 留下来 ~110 行误导性代码
- **保留**：`require_admin_password` helper + `ADMIN_PASSWORD_ENV` 常量（仍被 query_api 内联 cron 路由 import）

---

## 3. Phase 3 — 暂未做（review 报告剩下的，挑空清理即可）

| # | 项 | 简述 | 优先级 |
|---|---|---|---|
| F.1 | bare except 批量清理 | 散在 `white_pig/agents/cron/system` 等 ~20 处 | 低 |
| F.2 | `on_event` → `lifespan` | FastAPI ≥ 0.110 deprecated，升级时再处理 | 低 |
| F.3 | `realtime_quotes.py` `requests.get` | 同步 IO 占 threadpool；高频 1Hz 前端轮询时可能打满 → 改 `httpx.AsyncClient` 或 `asyncio.to_thread` 包装 | 中 |
| F.4 | 前端 `todayStr` 重复定义 | `page_strategy/page_search/page_trade/page_conditions` 各写一份；抽到 `new_app.js` | 低 |
| F.5 | `industry_leaders/routes.py` 写端点二次防护 | 当前 phase-1 token 已 gate；如果 agent 走 HTTP 写池，加 `require_admin_password` 多一层。**需要先确认调用方** | 中 |
| F.6 | `static/page_*.js` `prompt()/alert()` 滥用 | UX 问题，移动端体验差 | 低 |
| F.7 | `paper_trade_snippet` / `industry_leaders_snippet` 已删，但 `_industry_leaders_handlers` 等内部 limit=10000 硬编码与外部 API 上限脱钩 | 一致性问题 | 低 |
| F.8 | `decision_routes.py` 集成（本地有但 git 没） | 跟本次 PR 无关；用户什么时候想用就单独 commit | — |

---

## 4. 文件级 diff 索引

| 文件 | Phase | 关键改动 |
|------|-------|---------|
| `query_api.py` | 1, 2 | 鉴权 + 注入 fetch shim + 异常 trace_id + CORS + `/flash` 转 400 |
| `_error_utils.py` | 1 | 新增；`safe_error` helper |
| `cron_routes.py` | 1（保留 helper）, 2（删 router） | 156 → 50 行 |
| `api_routes.py` | 1（新增 import）, 2（重写 16 处异常） | 整体收紧 |
| `db.py` | 2 | 加查询上限常量 + `_check_date_window` |
| `strategy_routes.py` | 1 | 7 处 `str(e)` → `safe_error` |
| `paper_trade_routes.py` | 1 | 2 处 POST 写收紧 |
| `decision_routes.py` | 1 | 2 处异常收紧 |
| `sentiment_routes.py` | 1 | 路径穿越 + refresh 异常收紧 |
| `static/page_strategy.js` | 1 | best_tier render P0 XSS 修复 |
| `static/page_dashboard.js` | 1 | download_url 协议白名单 |
| `static/index.html` ✗ | 1 | **删除**（legacy） |
| `static/app.js` ✗ | 1 | **删除**（legacy 1712 行） |
| `static/style.css` ✗ | 1 | **删除**（legacy） |
| `static/industry_leaders_snippet.{js,css}` ✗ | 1 | **删除** |
| `static/paper_trade_snippet.{js,css}` ✗ | 1 | **删除**（孤儿 + 漏 escapeHtml） |

---

## 5. 验证脚本（拷贝即跑）

```bash
TOKEN=$(sudo cat /root/.fin-data/token)
H="X-Fin-Data-Token: $TOKEN"
EXT_IP=$(ip -o -4 addr show | awk '{print $4}' | sed 's:/.*::' | grep -v '^127\.' | head -1)

# Auth
curl -s -o /dev/null -w "localhost  %{http_code}\n" http://127.0.0.1:8000/api/v1/sources           # 期望 200
curl -s -o /dev/null -w "ext+token  %{http_code}\n" -H "$H" http://${EXT_IP}:8000/api/v1/sources    # 期望 200
curl -s -o /dev/null -w "ext-no-tok %{http_code}\n" http://${EXT_IP}:8000/api/v1/sources            # 期望 401

# 登录页脱敏
curl -s "http://${EXT_IP}:8000/" | grep -cE "8000|localhost|\.fin-data|~/"                          # 期望 0

# Path traversal
curl -s -H "$H" "http://${EXT_IP}:8000/api/v1/sentiment/report/download/..%2F..%2Fetc%2Fpasswd"     # 期望 invalid filename / 404

# DoS cap
curl -s "http://127.0.0.1:8000/flash?start=2025-01-01&end=2026-01-01" | head -c 200                 # 期望 invalid_request 365 days > 180

# 异常 sanitization
curl -s -H "$H" "http://${EXT_IP}:8000/api/v1/sources/__nonexistent__/dates" | head -c 200          # 期望 source_not_found，无 detail

# CORS wildcard rejection
FIN_DATA_CORS_ORIGINS='*' /root/.config/opencode/plugins/fin-data/.venv/bin/python3 \
  -c "import query_api"                                                                              # 期望 RuntimeError
```

---

## 6. 失败模式 / 操作注意

- **token 文件丢失**：服务自动生成新 token，所有外网客户端要更新；本机 skill 不受影响
- **运维误删 `/root/.fin-data/`**：同上
- **运维设了 `FIN_DATA_CORS_ORIGINS=*`**：服务启动直接失败（systemd 会反复 restart），看 `journalctl -u fin-data | grep RuntimeError`
- **加了 nginx 反代但没传 X-Real-IP**：所有外网请求被认作 localhost、直接免 token —— 配反代时**必须先禁用 localhost 旁路**或让 nginx 注入真实客户端 IP
- **某 skill 直接调外网 IP（不是 localhost）**：会 401。让 skill 配 `FIN_DATA_BASE_URL=http://localhost:8000`（默认就是）
- **测试环境想看完整异常 detail**：`FIN_DATA_DEV=1 systemctl restart fin-data`
