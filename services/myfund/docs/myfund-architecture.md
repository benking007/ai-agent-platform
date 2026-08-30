# myfund 系统架构（2026-08-30）

> 本文从「系统构成 + 数据流 + 存储 + 安全」四个视角描述 myfund 全貌。
> 估算口径 / 运维细节分别见 `docs/myfund-estimation.md`、`docs/myfund-ops.md`。

## 1. 系统构成与部署拓扑

```
浏览器 (myfund.work SPA)
   │  HTTPS
   ▼
caddy (:443 反代) ──► myfund (FastAPI, 127.0.0.1:8010, systemd myfund.service)
                          │
        ┌─────────────────┼──────────────────────┐
        ▼                 ▼                      ▼
   fin-data (:8000)   iFund (:8003)         data/workspaces/{uid}/
   行情聚合/代理      公募基金主源            产物/任务包/chat 日志
   (systemd)          (systemd ifund)
```

| 组件 | 角色 |
|------|------|
| myfund | 业务后端：认证、自选、估算、自动化任务、chat 诊断、通知 |
| fin-data | 数据面聚合：腾讯 qt 实时、XTick K 线、ASPD、Tushare 代理 + MySQL data_mirror |
| iFund | 公募基金主源：详情/类型/持仓/净值（三净值）/ trade_dates / fund_etf_linkage |
| SQLite `data/myfund.db` | myfund 自身业务库（25 表） |
| 文件系统 | `data/workspaces/{uid}/artifacts`（产物）、`data/jobs/{id}/`（chat job 日志）、`data/tasks/{id}/`（任务包） |

进程模型：单 uvicorn 进程 + `lifespan` 内 `asyncio.create_task(scheduler_loop())`（30s 调度 tick）。
无独立 worker 队列；异步任务（chat/构建/刷新）用 `asyncio.create_task` 进程内并发。
`WORKERS`/`UVICORN_WORKERS`/`WEB_CONCURRENCY` > 1 时启动拒绝（`MYFUND_DEBUG=1` 仅告警）。

工具面：静态注册约 36 个 + user_data MCP 3 个（watchlist_*）+ iFund MCP 约 11 个（`ifund_` 前缀）。

## 2. 模块职责（app/）

| 模块 | 职责 |
|------|------|
| `main.py` | FastAPI 入口：lifespan 建表 + 启动调度器 + 挂 19 组路由（auth/user/watchlist/watchlist_search/fund_nav/automation/package_view/channels/notify/proxy/chat/artifacts/templates/models/admin_users/agents_files/guides_files/hard_rules/index_files） |
| `config.py` | 环境变量（**以 `SERVICE_DIR/.env` 绝对路径加载**，JWT_SECRET 等） |
| `db.py` | SQLite 建表/连接/迁移 |
| `auth.py` | 注册/登录/JWT/Google OAuth；401 修复后前端清会话跳登录 |
| `watchlist.py` | 自选列表 CRUD + quote_cache 读写 + **45s 过期异步刷新**（`create_task(refresh_quotes_for_items)`） |
| `quotes.py` | 行情刷新引擎：腾讯 qt 批量实时价、52 周高低（**1h TTL 缓存**）、XTick/Tushare 兜底 |
| `fund_estimate.py` | **净值估算引擎**（九类策略 + ETF 血缘 + 最近交易日锚定 + 黄金规则），含 `FundDataClient`（iFund/fin-data/tushare 数据客户端） |
| `returns.py` | 区间收益唯一标准（fq 前复权/日历月回退） |
| `proxy.py` | fin-data 代理（quote batch / dossier / search / 52w 上游） |
| `chat.py` | AGIM 快速诊断：进程内 `run_agent`（`max_iter=100`），事件流写 `data/jobs/{id}/log.txt`，产物自动落盘 analyses/ |
| `agent_runtime.py` | agent harness（LLM 调用、工具面、事件、todo、max_iter 截断保护） |
| `automation.py` | 自动化任务 CRUD + 状态机 + 异步创建收口 |
| `automation_runner.py` | 任务执行器（executor/summarize 角色 + LLM harness + 通知收尾） |
| `scripts_runner.py` | 任务脚本化执行（task.json pipeline → subprocess 脚本链） |
| `build_planner.py` / `build_service.py` | creator 规划 + 异步构建（10min 超时） |
| `scheduler.py` | 30s tick：扫 due 自动化任务 + 构建巡检 |
| `notify.py` / `channels.py` | 5 通道通知（email/飞书/钉钉/微信/QQ）+ outbox + 决策链 |
| `tasksdk/` | 任务脚本数据面白名单 SDK（fin-data 8000 + iFund 8003） |
| `artifacts.py` | 产物落盘（analyses MD/HTML，write_artifact） |

## 3. 核心数据流

### 3.1 自选股实时刷新
```
前端 15s 轮询 GET /api/watchlist/quote-items
  → is_stale(updated_at, STALE_SECONDS=45)？
    → 过期：返回 stale=true + create_task(refresh_quotes_for_items)
      → 腾讯 qt 批量实时价（1 次调用全列表）
      → 52 周高低：_52W_CACHE 命中（1h）复用；miss 才拉 XTick / Tushare etf_daily / Google
      → upsert quote_cache
  → 前端下一轮 15s 后拉到新行情 → 行情底色条（涨红/跌绿渐隐）
```

### 3.2 基金估算
```
GET /api/fund/{code}/estimate
  → iFund detail + holdings + class（权威类型/仓位）
  → load_nav_history（iFund 三净值，adj 序列优先）
  → classify_strategy → 九类之一
  → ETF 血缘：/api/fund/{code}/linkage 命中且腾讯 ETF 行情可用 → etf_linkage（涨幅×0.95）
  → 黄金类：上海金→T+D（拒夜盘价）/ AU9999 / 伦敦金；非交易时段回落实际涨幅
  → 时间锚定：/api/trade-dates/latest（最近交易日）
  → 兜底：Tushare fund/nav（fin-data mirror）、fund/portfolio（LRU 1h）、fund/div
  → est 输出（est_change_pct/confidence/strategy/note/disclaimer/nav_date）
```

### 3.3 Chat 穿透诊断
```
POST /api/chat → job（status running）→ 进程内 run_agent(role=invest, max_iter=100)
  → 工具面：watchlist / iFund / fin-data / web / memory / todo
  → 事件流（todo/tool/thinking/answer/artifact）写 data/jobs/{id}/log.txt
  → 完成：answer 落 chat_message + generate_analysis_artifacts（analyses/*.md|html）
  → 产物内容 = 最终 answer 文本（故 answer 截断 → 空壳产物，max_iter 保护线 48+）
```

### 3.4 自动化任务
```
创建（自定义/模板/chat 提案/run-proposal）→ status=building
  → 后台构建（creator 生成 prompt + 任务包 data/tasks/{id}/，10min 超时）
  → active → scheduler 30s 扫描 due（enabled=1 AND active）
  → 命中：scripts_runner 执行脚本包（tasksdk 白名单）→ 产物
  → needs_harness：executor LLM 润色 → notify（决策链：任务指定>默认>优先级）
```

## 4. 存储（SQLite 25 表）

| 域 | 表 |
|----|----|
| 用户 | user / user_memory / subscription |
| 认证 | notification_binding（通道绑定） |
| 自选 | watchlist_group / watchlist_item / quote_cache |
| 基金 | fund_nav_cache / fund_estimate_cache / fund_estimate_error / gold_close_cache |
| 聊天 | chat_session / chat_message |
| 自动化 | automation_task / automation_run / automation_confirm / task_template |
| 通知 | notification_channel / notification_outbox / message_channel |
| 其他 | model / security_catalog / user_point_account / user_point_transaction / … |

外部存储：fin-data MySQL（行情/镜像）、iFund SQLite/MySQL（基金库）、文件系统（产物/任务包/job 日志）。

## 5. 安全边界

- **JWT 认证**：HS256，7 天；密钥来自 `.env`（64 字节）；401 → 前端清会话跳 `/login?expired=1`
- **数据面隔离**：任务脚本仅 tasksdk（fin-data + iFund 白名单端点），禁裸网络/写文件
- **产物访问**：`/api/artifacts` 归属校验 + realpath 防穿越 + 256KB 上限
- **代理层**：`_proxy_get` 上游失败 502（搜索等硬依赖）；`_soft_get` 软失败降级（估算/行情）
- **估算容错**：`estimate()` 全异常兜底返回 empty_estimate，不 500
- **限流防护**：52w 1h TTL、行情 45s 过期、Tushare 走 mirror/LRU（见 ops 文档 §4）

## 6. 演进注意

- 一切收益率走 `returns.py`、估算走 `fund_estimate.py`，禁止旁路实现
- 新数据源先经 fin-data 代理接入（保持 myfund 单数据面）
- 服务重启策略：代码改动 `systemctl restart myfund`；前端 build 无需重启（实时 serve dist）
