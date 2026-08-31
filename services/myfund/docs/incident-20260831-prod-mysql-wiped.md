# P0 事故记录：测试套件清空生产库 myfund（2026-08-31）

> 严重级别：P0（生产数据丢失，24 表被 TRUNCATE 后写入测试数据）
> 影响时长：约 21:50 事故发生 → 23:20 恢复完成（恢复过程 ~5 分钟）
> 状态：已恢复 + 已加固 + 已回归

## 1. 事故摘要

2026-08-31 22:49（UTC+8），myfund 生产库（阿里云 RDS MySQL，库 `myfund`）全部 24 表被
**TRUNCATE 清空**，随后被测试套件写入批量测试账号（user 表 1–45 行为 `aux_charge_user` /
`mem_empty` / `profile_test_*` 等测试用户名，created_at 集中在 22:49:26–22:49:51）。
真实数据全部丢失：benking（id=15）等 57 个用户、chat_session 144→8、automation_run 501→67、
watchlist_item 41→7、notification_outbox 41→0、user_memory 26→6、user_point_transaction 448→(测试残留)。

## 2. 根因（因果链完整还原）

1. **触发者**：agim job **#4671**（agent=cursor，22:41:11–22:50:12 UTC+8）。
   任务要求「跑全量 pytest（基线 63 模块）」，cursor 直接执行：
   ```
   .venv/bin/python -m pytest -q --tb=line
   ```
   （见 cursor transcript `~/.cursor/projects/.../662d912b-.../662d912b-....jsonl`，
   命令 `.venv/bin/python -m pytest -q --tb=line` 与 `-q --tb=no --ignore=...`）

2. **裸跑 pytest 未走 run_tests.sh**：`run_tests.sh` 会把 `MYFUND_TEST_LOCAL_*` 注入为
   `MYFUND_DB_*`（本地 MariaDB `myfund_test_local`），并逐文件子进程隔离 + flock 串行。
   cursor 绕过该脚本直接 `python -m pytest`，环境里没有测试库注入，
   `app/config.py` 从 `.env` 读到**生产库配置**（`MYFUND_DB_*` = RDS `myfund`，`DB_ENGINE=mysql`）。

3. **测试文件自身把 RESET 置 1**：`tests/test_db_mysql.py` 顶部
   ```python
   os.environ.setdefault("MYFUND_TEST_RESET", "1")
   ```
   pytest 收集该文件时进程级 `MYFUND_TEST_RESET=1` 生效（同进程其他测试模块可见）。

4. **init_db 无目标库校验**：`app/db.py` 的 `init_db()` 在 `MYFUND_TEST_RESET=1` 时直接对
   **当前连接目标**执行 `_mysql_truncate_all()`（24 表 TRUNCATE）或 `_mysql_drop_all()`，
   不检查库名是否为测试库。于是 TRUNCATE 打到了生产库 `myfund`。

5. **时间吻合**：job #4671 执行窗口 22:41–22:50 与测试账号 created_at 22:49:26–22:49:51 完全重叠；
   uvicorn 日志无 22:49 请求记录（直连库写入，不走 API）；agim audit 无该时段 invocation（cursor 直连 shell）。

## 3. 恢复过程

1. 定位备份：`backup/myfund_aliyun_20260831.sql`（**16:59 从 RDS mysqldump**，含完整生产数据：
   user 57、automation_run 501、chat_session 144、chat_message 346、watchlist_item 41、
   notification_outbox 41、user_memory 26、user_point_transaction 448、security_catalog 15950）。
2. 留存污染态快照：`backup/myfund_POLLUTED_20260831_2249.sql`（90KB，事故现场，供复盘取证）。
3. 停 myfund.service → `mysql < myfund_aliyun_20260831.sql`（dump 自带 DROP TABLE IF EXISTS，直接覆盖）。
4. 起服务 → 验证：health ok；user 57（benking id=15 admin enabled=1）；automation_run 502；
   chat_session 145；watchlist_item 42。
5. 备份文件 SHA 与迁移文档记录一致（`myfund.db.bak` 为 10:13 SQLite 次级备份，未使用）。

## 4. 防复发加固（已提交）

### 4.1 `app/db.py`：init_db 目标库守卫

新增 `_assert_reset_target_is_test_db()`：`MYFUND_TEST_RESET=1` 触发 TRUNCATE/DROP 前校验
`config.MYFUND_DB_NAME`，仅允许测试库名（白名单 `myfund_test` / `myfund_test_local`，
或 `*_test` / `test_*` 模式），生产库名（`myfund` 等）直接 `RuntimeError` 拒绝。

### 4.2 `tests/test_db_mysql.py`：回归测试

新增 `ResetTargetGuardTests` 5 条：生产库名拒绝 / 远程测试库放行 / 本地测试库放行 /
其他生产库名（fin-data）拒绝 / 空库名拒绝。

### 4.3 验证

- 全量回归 `./run_tests.sh`：63 模块 0 失败（~101s，本地 MariaDB）
- 模拟事故场景（`MYFUND_TEST_RESET=1` + `MYFUND_DB_NAME=myfund`）→ 确认被拒

## 4b. 恢复后的二次补齐（16:59 之后上线的库变更）

用户提示：16:59 dump 之后、22:49 污染之前，代码有对数据库的变更（新表/新列/预设值），
恢复 dump 后需一并补齐，否则会回退到 16:59 的旧状态。核对结论：

| 变更项 | 来源 | 状态 |
|---|---|---|
| `app_settings` 表（维护模式开关） | aba4a18 | 已存在（服务启动 init_db 自动建），残留行 maintenance_mode=0 无害 |
| `fund_nav_return` 表（区间收益持久表） | 工作区未提交（job 4678） | 已存在（init_db 自动建，空表由 worker 填） |
| `automation_run.warning` 列 | aba4a18 | 已存在（`ensure_automation_run_warning_column` 幂等补列） |
| `chat_session.session_uuid` 列 + 唯一索引 | eb009ea/1771a33 | dump 已含该列；145/145 行已 backfill |
| `chat_job` 表（投递表） | eb009ea/1771a33 | dump 已含，结构一致 |
| `task_template` 15 条（含 W3-CHG/F1-EPS/F2/F3） | 2381f0d 等 | 与 dump 一致，齐全 |
| **`model.max_tokens` 预设值 8192/8192/4096 → 393216** | b6fc2e9 | **唯一数据倒退，已 UPDATE 修正为 393216×3** |

核对方法：16:59 dump vs 22:49 污染态快照 vs 当前生产库三向对比（表清单、SHOW COLUMNS
列级 diff、种子数据行数与内容）。列级 diff 脚本结论：所有代码期望列均存在，
extra 列均为 `{TS}` 模板占位的时间戳列，非真实差异。

## 5. 教训与后续

- **禁止裸跑 pytest**：myfund 测试必须走 `./run_tests.sh`（注入测试库 + 子进程隔离 + 串行锁）。
  任何 agent（cursor/agim）验收测试时一律用 run_tests.sh / verify.sh，不得直接 `python -m pytest`。
- **测试入口自检**：测试文件顶部若 setdefault `MYFUND_TEST_RESET=1`，应同时强制 `MYFUND_DB_NAME`
  为测试库，避免污染同进程其他模块（本次事故的直接放大因素）。
- **数据备份频率**：生产库每日 mysqldump（当前 16:59 的备份救了命）；建议 cron 每日自动备份 RDS。
- **agent 派发约束**：给 coding 代理（cursor/codex）的任务 brief 中，凡涉及 myfund 测试，
  明确「必须用 `./run_tests.sh`，禁止裸 pytest / 直连生产库」。
