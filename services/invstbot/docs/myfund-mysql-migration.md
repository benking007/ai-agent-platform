# myfund SQLite → MySQL（阿里云 RDS）迁移：上线切换与回滚

> 文档定位：运维切换记录 + 回滚手册。不包含任何密码明文，仅列环境变量键名。
> 切换时间：2026-08-31 10:50（Asia/Shanghai）；由系统管理员/运维 lane 执行。
> 双引擎设计、本地 MariaDB 测试方案与迁移踩坑见 `docs/myfund-architecture.md` §4 / §7 / §8。

## 1. 迁移完成状态

- 存储层已从本地 SQLite（`services/invstbot/data/myfund.db`）切换到阿里云 RDS MySQL，库名 `myfund`，共 **24 张表**，数据对账已通过（由迁移 lane 完成）。
- 服务代码已改：`app/db_engine.py` 按 `DB_ENGINE` 选择引擎；`.env` 已配置 `DB_ENGINE=mysql` 与 `MYFUND_DB_*`。
- **8010 服务已切换完成**：当前进程（PID 258184）由 systemd 拉起，运行新代码，API 数据源为 MySQL。

## 2. 连接配置说明（键名，无明文）

配置文件：`services/myfund/.env`（systemd `myfund.service` 通过 `EnvironmentFile` 加载）。

| 键名 | 说明 |
|------|------|
| `DB_ENGINE` | 取值 `mysql`（当前）或 `sqlite`（回滚） |
| `MYFUND_DB_HOST` | RDS 实例地址 |
| `MYFUND_DB_PORT` | RDS 端口（3306） |
| `MYFUND_DB_NAME` | 库名（生产 `myfund`；**`myfund_test` 为测试库，勿动**） |
| `MYFUND_DB_USER` | RDS 账号 |
| `MYFUND_DB_PASSWORD` | RDS 密码（只存于 .env，勿写入日志/文档） |
| `JWT_SECRET` | JWT 签名密钥（API 验证用，勿泄露） |

注意：生产库 `myfund` 按约定**只读**，禁止写入任何测试数据。

## 3. 服务运行与重启方式（重要）

8010 由 **systemd 托管**（`myfund.service`，`Restart=always`，`RestartSec=3`）：

```bash
systemctl status myfund.service
systemctl restart myfund.service     # 正常重启/切换
```

- 工作目录：`/root/workspace/ai-agent-platform/services/myfund`
- ExecStart：`.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8010 --log-level info`
- 日志：`services/myfund/logs/uvicorn.log`

⚠️ 不要用 `kill` 直接杀进程来"重启"——systemd 会在 3 秒内自动拉起新进程；
也不要再用 bgjob 另起 8010 实例，会因端口被 systemd 实例占用而绑定失败（本次切换中即发生一次，bgjob 实例已失败退出，无残留）。

## 4. 回滚步骤（切回 SQLite）

前提：回滚前确认已停止向 MySQL 写入（当前服务只读 MySQL，无写）。

1. 停服务：
   ```bash
   systemctl stop myfund.service
   ```
2. 恢复 SQLite 备份（如无 .bak 则跳过，直接用现存的 myfund.db）：
   ```bash
   cd /root/workspace/ai-agent-platform/services/invstbot/data
   cp -p myfund.db.bak myfund.db      # 备份默认保留
   ```
3. 改引擎配置（`services/myfund/.env`）：
   ```
   DB_ENGINE=sqlite
   ```
   （MySQL 连接参数 `MYFUND_DB_*` 保留不删，便于再次切回。）
4. 启动：
   ```bash
   systemctl start myfund.service
   ```
5. 验证：
   ```bash
   curl -s http://127.0.0.1:8010/api/health
   # 用 JWT 调 /api/watchlist 等，确认数据来自 SQLite
   ```

## 5. 上线验证记录（2026-08-31）

### 5.1 切换前基线

- 旧进程：PID **212729**，启动于 **2026-08-31 10:01:10**（旧代码/SQLite）
- SQLite `data/myfund.db` 行数：
  - `automation_run` = **475**
  - `user_point_transaction` = **391**
  - `watchlist_group` = **16**

### 5.2 切换动作

- 10:50:38 kill 旧进程 212729 → systemd 自动拉起新进程
- 新进程：PID **258184**，启动于 **2026-08-31 10:50:39**（systemd `myfund.service`，新代码/MySQL）
- 另：bgjob 尝试 `myfund-uvicorn`（job 20260831-105042-myfund-uvicorn-11b7）因端口占用绑定失败，exit_code=3，已退出，无残留进程。

### 5.3 API 验证（数据源 = MySQL）

- `GET /api/health` → `{"status":"ok","frontend_build":"BVabCLFJ"}`
- user15 JWT → `GET /api/watchlist`：默认组 id=13「默认」，`item_count=13`，返回真实基金/股票条目；`GET /api/chat/sessions`：返回多条会话（MySQL `chat_session` 总数 141，user15=62）。
- **决定性证据**：MySQL 独有的 watchlist_group `(user126, group 36)`、`(user127, group 37)` 在 SQLite 中不存在；用 user126 JWT 调 `/api/watchlist` 返回组 36（item 64 华夏成长混合）→ 证明 API 读 MySQL。
- user126 `chat_session`：API 返回 `[]`，MySQL 计数 = 0，一致。

### 5.4 MySQL / SQLite 行数对照（观察窗 10:52:41 → 10:54:42）

| 表 | SQLite(切换前) | SQLite(观察窗末) | MySQL(观察窗末) |
|----|---------------|------------------|------------------|
| automation_run | 475 | 475 | 475 |
| user_point_transaction | 391 | 391 | 410 |
| watchlist_group | 16 | 16 | 18 |
| chat_session | 141 | 141 | 141 |
| watchlist_item | - | - | 36 |

- SQLite 在观察窗内**无任何增长**（停写确认）。
- MySQL 行数多于 SQLite（user_point_transaction 410>391、watchlist_group 18>16）为迁移前已存在的差异（MySQL 为对账通过的目标数据），非本次切换引入。
- `fuser`/`lsof`：无任何进程持有 `data/myfund.db`（旧进程已死，新进程不打开 SQLite）。

### 5.5 SQLite 备份

- 备份文件：`services/invstbot/data/myfund.db.bak`
- 大小 6901760 字节；SHA-256 与 `myfund.db` 一致：`a1ebc93b7f27fb0feceea283c035d617aeddf52bdcf1c6f6c0f5476dd7830bb5`

## 6. 遗留风险 / 备注

1. **数据差异**：MySQL 的 `user_point_transaction`/`watchlist_group` 比本地 SQLite 备份多（410 vs 391 / 18 vs 16）。若回滚到 SQLite 会丢失这些行，需业务确认可接受；建议以 MySQL 为最终数据源，不主动回滚。
2. 观察窗内无自动化任务写入（MySQL 计数未增长），属正常业务静默期；已通过"SQLite 无打开句柄 + 新进程读 MySQL 决定性证据"确认停写。
3. `MYFUND_KEY_ENC_KEY` 未配置：`model.api_key` 仍明文落库（P2-22 降级，未引入 cryptography），与本迁移无关，但属已知风险。
4. 密码卫生：本文档及切换过程未记录任何密码明文，仅引用 `.env` 键名。
