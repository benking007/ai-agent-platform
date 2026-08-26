# myfund 后端

自选股 / 自选基金 + 诊断自动化（第一期后端）。FastAPI 服务，端口 **8010**
（原 8002 已被 resonance.service 常驻占用，故迁移至 8010；PRD 8.3 中的 8002 以实际部署为准），
金融数据全部由 fin-data 服务（`services/fin_data`，端口 8000）代理提供。

## 目录结构

```
services/myfund/
├── app/
│   ├── __init__.py
│   ├── main.py        # FastAPI 入口（lifespan 自动建表）
│   ├── config.py      # 环境变量配置（端口/上游/JWT/重试/熔断等）
│   ├── db.py          # SQLite 建表 + 连接工具
│   ├── auth.py        # 注册 / 登录 / JWT / Google OAuth / /api/user/me
│   ├── watchlist.py   # 自选列表 CRUD（stock / fund）
│   ├── automation.py  # 自动化任务 CRUD（/api/automations，W1–W6 模板）
│   ├── channels.py    # 消息通道配置占位（/api/channels，wechat/email/telegram）
│   ├── proxy.py       # fin-data 代理（quote / dossier，含 composite 回退）
│   └── chat.py        # AGIM 快速诊断（bgjob 后台执行）+ 任务状态 + 重试/熔断
├── scripts/
│   └── agim_ask.mjs   # AGIM 诊断入口：standalone 脚本，复用 agim dist 生产装配
├── data/              # myfund.db（首次启动自动创建）
├── requirements.txt
├── .env.example
├── deploy.sh
└── README.md
```

## 快速启动

```bash
cd services/myfund
cp .env.example .env        # 按需修改（JWT_SECRET 必改；Google OAuth 第一期可留空）
bash deploy.sh install      # 建 venv + 装依赖 + 建表
bash deploy.sh start        # 后台启动（0.0.0.0:8010）
bash deploy.sh health       # 健康检查
# 其他：stop / restart / status / logs / systemd-install
```

手工启动（前台调试）：

```bash
cd services/myfund
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8010 --reload
```

## 环境变量（见 .env.example）

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `FIN_DATA_BASE_URL` | `http://127.0.0.1:8000` | fin-data 上游基址 |
| `MYFUND_AGIM_ENABLED` | `0` | 1 时 POST /api/chat 真正后台执行 agim CLI |
| `AGIM_HOME` | `~/.agim` | agim 安装目录（bgjob wrapper 位于 `${AGIM_HOME}/scripts/bgjob`） |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | 空 | 未配置时 Google OAuth 返回 501 |
| `GOOGLE_REDIRECT_URI` | `http://127.0.0.1:8010/api/auth/oauth/google/callback` | Google 回调地址（config.py 默认值同为 8010，两处一致） |
| `JWT_SECRET` | 开发默认值 | 生产必须改（建议 `openssl rand -hex 32`） |
| `DB_PATH` | `services/myfund/data/myfund.db` | SQLite 路径 |
| `MYFUND_CHAT_RETRY_MAX` | `3` | 诊断内层命令最大尝试次数（含首次，即最多 2 次重投） |
| `MYFUND_CHAT_RETRY_BASE_BACKOFF` | `2` | 重试指数退避基数（秒：2s/4s/8s…） |
| `MYFUND_CHAT_BREAKER_THRESHOLD` | `5` | 连续失败 ≥N 次触发熔断（503，不创建 job） |
| `MYFUND_CHAT_BREAKER_COOLDOWN` | `60` | 熔断冷却窗口（秒），窗口内任一成功即重置 |
| `AGIM_CLI_ENTRY` | `scripts/agim_ask.mjs` | AGIM 诊断入口（可覆盖为任意等价 CLI，须接受 `--prompt/--json/--timeout`） |
| `MYFUND_AGIM_NODE` | `bun` | 运行 agim 入口的 JS 运行时（见下方说明） |

## 端点清单

### 用户与认证
| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/auth/register` | 注册 `{username, password}`，pbkdf2_hmac 加盐哈希（260000 迭代），返回 JWT |
| POST | `/api/auth/login` | 登录，返回 JWT（HS256，7 天） |
| GET | `/api/auth/oauth/google` | 跳转 Google 授权页（未配置 env 时 501） |
| GET | `/api/auth/oauth/google/callback` | 回调：换 token + 取用户信息 + 签发 JWT |
| GET | `/api/user/me` | 当前用户（需 JWT） |

### 自选列表（均需 JWT）
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/watchlist?type=stock\|fund` | 查询自选（type 可选） |
| POST | `/api/watchlist` | 添加 `{type, symbol, name?, market?}`，按 user+type+symbol 去重（重复 409） |
| DELETE | `/api/watchlist/{id}` | 删除本人自选条目（不存在/非本人 404） |

### 自动化任务（均需 JWT）
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/automations` | 我的任务列表（新→旧） |
| POST | `/api/automations` | 创建 `{name, task_type, schedule_type, schedule_value, symbols?, enabled?}`（201）；task_type/schedule_type 非法 422 |
| PATCH | `/api/automations/{id}` | 部分更新（仅本人；无字段 400，不存在 404） |
| DELETE | `/api/automations/{id}` | 删除（仅本人，204；不存在 404） |

> task_type：W1_WATCH_TIME / W2_WATCH_REASON / W3_CONDITION / W4_PORTFOLIO_REVIEW / W5_INDUSTRY_CHAIN / W6_SCHEDULED_REPORT；
> schedule_type：cron / interval / daily。一期仅配置 CRUD，**调度执行未接入**（见项目档案遗留）。

### 消息通道（均需 JWT，一期配置占位，不接真实推送）
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/channels` | 当前用户全部通道；未配置时补齐默认三条 wechat/email/telegram（enabled=false） |
| PUT | `/api/channels/{type}` | 更新或创建 `{enabled, config?}`；type 仅 wechat/email/telegram（非法 422） |

### fin-data 代理
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/quote/batch?symbols=a,b,c` | 代理 `fin-data /api/v1/realtime/quotes`（超时 5s，上游不可达 502） |
| GET | `/api/dossier/stock/{code}` | 代理 `fin-data /api/v1/composite/stock-dossier?code=...&preset=basic`（composite 失败时回退原子端点拼装，返回 200 + source 标注） |
| GET | `/api/dossier/fund/{code}` | 组合 `fund/nav` + `fund/basic`（fund-dossier 已知 500，禁止使用） |

### Chat 快速诊断（均需 JWT）
| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/chat` | `{message, symbols?}`（message ≤8000 字符，超长 422），经 bgjob wrapper 后台执行 AGIM CLI，返回 202 `{job_id, log_path}`；`MYFUND_AGIM_ENABLED!=1` 时 501；熔断打开时 503 不创建 job |
| GET | `/api/chat/jobs/{job_id}` | 查询 bgjob 状态与日志尾部；未知 job_id 404；终态（done/failed）回写 chat_session.status 并计入熔断计数 |

### 其他
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/health` | 健康检查（status / service / fin_data_base_url / agim_enabled） |

## 说明

- 数据库：SQLite（`data/myfund.db`），首次启动自动建表；`user` / `watchlist_item` / `automation_task` /
  `message_channel` / `chat_session` 为第一期表，`subscription` 为订阅占位表。
- AGIM 诊断通道：`run_agim_diagnosis()` 拼装 `bgjob start <slug> -- bash -c '<内层脚本>'` 命令后台执行
  （见 `app/chat.py`）。内层脚本运行 `scripts/agim_ask.mjs`——standalone Node 脚本，直接 import agim 仓库
  已编译产物（`dist/core/llm/registry.js` 的 loadFromConfig + `dist/plugins/agents/agim-agent/factory.js`
  的 nativeAgentAdapter），复用生产 AgentHarness 装配（provider 解析 + 工具面 + system prompt），
  非交互单轮诊断，不依赖 TTY。`MYFUND_AGIM_ENABLED=1` 且 `${AGIM_HOME}/scripts/bgjob` 存在时才真正执行
  （bgjob wrapper 需先 `agim start` 安装）。
- **AGIM_NODE 默认 bun 的原因**：本机 PATH 首位 node 为 `/snap/bin/node`（snap 软链），其 stdout 被重定向到
  普通文件时（bgjob 正是写 log 文件）会静默零输出；`/usr/local/bin/bun` 1.3.14 实测可正常跑 agim_ask.mjs
  且文件重定向输出完整。部署环境差异可经 `MYFUND_AGIM_NODE=node` 覆盖为任意解释器。
- 稳定性：内层命令失败（退出码非 0）自动重投 ≤`MYFUND_CHAT_RETRY_MAX` 次（指数退避，日志含
  attempt/backoff/原因）；连续失败 ≥`MYFUND_CHAT_BREAKER_THRESHOLD` 次触发熔断（503，冷却
  `MYFUND_CHAT_BREAKER_COOLDOWN` 秒，窗口内任一成功即重置）。
- 依赖保持精简（fastapi / uvicorn / pyjwt / httpx），无编译依赖。
