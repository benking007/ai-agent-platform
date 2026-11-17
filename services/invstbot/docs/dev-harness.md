# myfund 开发验证 Harness

对照 agim 编码工具链：`agim_diagnostics`（lint）/ `agim_test_run`（单测）/ `agim_quality_gate`（一站式）。
本目录提供 **bash + 现有工具**（ruff / `.venv` / node）的等价入口，给 creator / 子代理写任务脚本时用。

路径均相对 `services/invstbot/`，脚本从自身位置解析仓库路径，**不依赖 cwd**。

## 命令速查

| 场景 | 命令 | 何时用 |
|---|---|---|
| 后端全量单测（**57 模块**，子进程隔离） | `./run_tests.sh` | **仅**共享层改动（db.py / db_engine.py / schema_mysql.py / config.py / auth token / scheduler）或提交 / 发布前；平时禁止。默认本机 MariaDB `myfund_test_local`；`MYFUND_TEST_REMOTE=1` 才打 RDS `myfund_test` |
| 单文件 / 单模块 | `./run_tests.sh app/tests/test_build_planner.py` 或 `.venv/bin/python -m unittest app.tests.test_build_planner -q` | 只动一个模块，先快速红绿 |
| Ruff lint（忽略存量风格 UP009 等） | `.venv/bin/ruff check app --select E,F --ignore UP009,E402,E501,F401,F841` | 新增/改 Python 后；与 `verify.sh` 阶段 1 一致 |
| Ruff 格式检查 | `.venv/bin/ruff format --check app` | 看现有树是否已格式化；**存量约 30+ 文件未对齐，勿借此批量改应用代码** |
| Ruff 自动修（机械项） | `.venv/bin/ruff check app --select E,F --ignore UP009 --fix` 然后 `.venv/bin/ruff format app` | 仅对自己刚写的文件；全树 `--fix` 会大面积改历史债 |
| 前端单测 | `cd ../../apps/myfund-web && node --test src/lib/*.test.js` | 改了 `src/lib/*` 纯函数 |
| 前端构建 | `cd ../../apps/myfund-web && npm run build` | 改了前端页面/构建入口；不改 vite 配置 |
| **一站式质量门禁** | `bash scripts/verify.sh` | 相当于 quality_gate：python lint+单测 + web build+单测 |
| 只要后端 | `bash scripts/verify.sh --python-only` | 只动后端 / 任务脚本 |
| 只要前端 | `bash scripts/verify.sh --web-only` | 只动 `apps/myfund-web` |
| 允许 ruff 改文件 | `bash scripts/verify.sh --fix` | 明确要格式化时；**会改 Python 源码** |
| **端到端冒烟（活 8010）** | `MYFUND_SMOKE_USER=… MYFUND_SMOKE_PASS=… bash scripts/smoke_e2e.sh` | 验证创建任务 building→active→prompt→删除；**不重启 8010** |

`verify.sh` 约 2–4 分钟；任一启用阶段失败退出码非零，阶段 3 打印 `python/web/overall PASS|FAIL`。

`smoke_e2e.sh` 只读 `MYFUND_SMOKE_USER` / `MYFUND_SMOKE_PASS`（缺则报错退出），可选 `MYFUND_SMOKE_BASE`（默认 `http://127.0.0.1:8010`）。凭据不要写进仓库。

## 何时用哪个

**第一步永远是定位改动面**（改的模块/函数，依赖方向），再选定向集；禁止不看改动面就全量。

### 改动 → 定向测试集映射

| 改动面 | 定向集（约 2-3 分钟） |
|---|---|
| 估算 / 净值 / 行情 | `test_fund_estimate test_fund_nav test_quotes test_fund_lookthrough test_returns` |
| 聊天 / Agent | `test_chat_p3 test_chat_sessions test_agent_runtime test_agent_tools` |
| 认证 / 用户 / 积分 | `test_auth_email test_user_profile test_points_aux_charge test_admin_users` |
| 自选 / 分组 | `test_watchlist_groups`（涉及行情再加 `test_quotes`） |
| 自动化任务 | `test_automation_creator test_automation_runner test_build_planner` |
| **共享层**（db / db_engine / schema_mysql / config / auth token / scheduler / main） | **全量 `./run_tests.sh`**（被所有模块依赖，无法定向） |

判断依据：估算/聊天/自动化互相不 import，单向依赖 → 改动不波及就绝不跑。前端同理：只跑相关组件测试 + `npm run build`。

1. **写/改纯 Python 逻辑**（含 `templates/task_scripts/`）：先单模块 unittest → 再按上表跑定向集（`bash run_tests.sh tests/test_a.py tests/test_b.py`，支持传文件列表）。
2. **写/改前端 `src/lib`**：`node --test` → `verify.sh --web-only`。
3. **全量时机**：仅共享层改动、提交 / 发布前一次（`verify.sh` 全量）。
4. **本地 8010 已在跑、要验证异步构建闭环**：`smoke_e2e.sh`（health → 登录 → 建 `smoke-<时间戳>` 任务 → 立刻断言 `building` → ≤90s 轮询 `active` → prompt 非空 → DELETE）。building 期间 `GET /api/automations/{id}` 与 DELETE 为 409，冒烟走列表轮询。
5. **不要**用冒烟替代单测；不要为了跑门禁去重启 8010；不要盲目全量回归。

## 模板脚本开发流程

任务脚本约定见 `templates/task_scripts/README.md`：stdout **仅一行 JSON**，stderr 打日志，入口 `--task-id` / `--date`，可选 `--dry-run`。

推荐顺序（planner 与 runner 已按此自检）：

1. **语法**  
   `python -m py_compile templates/task_scripts/compute_threshold.py`  
   （`app/build_planner.py` 规划任务包时会对拷贝后的脚本做同样的 `py_compile`。）
2. **试跑**  
   `PYTHONPATH=. python templates/task_scripts/compute_threshold.py --task-id 0 --date 2026-08-27 --dry-run`  
   需要时设 `MYFUND_TASK_DIR` / `MYFUND_TASK_SNAPSHOT` / `MYFUND_TASK_PARAMS`。`--dry-run` 无副作用。
3. **compute 单测**  
   `.venv/bin/python -m unittest app.tests.test_build_planner app.tests.test_scripts_runner -q`  
   覆盖：任务包拷贝 `compute_*.py`、阈值/事件 `hit`、pipeline 执行。改了 compute 逻辑必跑这两份。
4. **门禁**  
   `bash scripts/verify.sh --python-only`。

新脚本放进 `templates/task_scripts/` 后，确认 `_common.py` 参数解析与 stdout JSON 契约，再挂到 `build_planner.TYPE_SPECS` 的 pipeline（若该类型走脚本包）。

## 备注

- 后端测试入口是 `run_tests.sh`（逐文件子进程 + flock 串行），不要用一次 `unittest discover` 全量加载（连接配置 / 测试库会在 import 期打架）。默认 `DB_ENGINE=mysql` 打本机 `myfund_test_local`（schema 预热一次，每模块 TRUNCATE）；`DB_PATH` 仅 `DB_ENGINE=sqlite` 回滚路径。本地化方案见 `docs/myfund-architecture.md` §7。
- **进程内缓存需测试隔离**：`quotes._52W_CACHE`（1h TTL）会跨用例污染——涉及缓存读写的用例在 `setUp` 清空（见 `tests/test_quotes.py` Fetch52wFundTests）。
- 本 harness **不新增 npm/pip 依赖**，不改应用代码，不动 `fin_data`。
- 全树 `ruff format --check app` 当前会因历史格式失败。`verify.sh` 默认**只报不挡门禁**（不改应用代码）；`--fix` 才会写入。若要升为硬门禁或单独开 format chore，由父代理决定。
