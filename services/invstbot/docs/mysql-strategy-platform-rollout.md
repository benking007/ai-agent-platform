# Strategy Platform Phase 1：MySQL 生产发布手册

> 适用：生产 MySQL 8.0，测试 SQLite。变更为纯新增表、列和索引，不删除、不重命名、不回填覆盖旧数据。

## 1. 兼容矩阵

| 数据库状态 | 旧自动化 API | 新策略/组合 API | run 关联 |
|---|---|---|---|
| 尚未迁移 | 保持可用 | 返回 503 + 缺失表清单 | 沿用旧 run 列 |
| 只建部分表/列 | 保持可用 | 未满足依赖时返回 503 | 只在四个 run 关联列齐全时启用 |
| 完整迁移 | 同事务生成/同步 StrategyRevision | 可用 | 固化 strategy/revision/portfolio snapshot/hash |
| 应用回滚、DB 保留新 schema | 旧版本可继续读写旧列 | 新 API 暂停 | 新列和新表保留，不影响旧 SQL |

应用启动会尝试幂等建表；生产服务账号没有 DDL 权限时只记录告警并继续提供旧能力。生产迁移必须使用 DBA 通道先行完成。

## 2. 发布前检查

1. 确认最近一次可恢复备份和恢复演练记录有效。
2. 在隔离 MySQL 8 测试库执行全量迁移与应用回归；SQLite 回归不能替代 MySQL 方言验证。
3. 确认 `MYFUND_ALLOW_PROD_DB_NAME=1` 是本次运维窗口的显式授权，不把 DBA 密码写入 shell 历史、源码或日志。
4. 保持旧应用实例在线；本次 schema 全部为 additive，可先 schema、后应用。

## 3. 测试库演练

```bash
MYFUND_DBA_HOST=<test-host> \
MYFUND_DBA_USER=<dba-user> \
MYFUND_DBA_PASSWORD=<from-secret-store> \
MYFUND_DBA_NAME=myfund_test \
.venv/bin/python scripts/migrate_schema.py --dry-run

MYFUND_DBA_HOST=<test-host> \
MYFUND_DBA_USER=<dba-user> \
MYFUND_DBA_PASSWORD=<from-secret-store> \
MYFUND_DBA_NAME=myfund_test \
.venv/bin/python scripts/migrate_schema.py

MYFUND_DBA_HOST=<test-host> \
MYFUND_DBA_USER=<readonly-or-dba-user> \
MYFUND_DBA_PASSWORD=<from-secret-store> \
MYFUND_DBA_NAME=myfund_test \
.venv/bin/python scripts/migrate_schema.py --verify-only
```

`--verify-only` 只读检查六张新表的完整字段与索引、`automation_task` 三个关联列、`automation_run` 四个关联列和关联查询索引；未就绪退出码为 1。历史上若曾人工创建同名但不完整的表，校验会明确失败，不会把“表名存在”误报为可发布。

## 4. 生产执行顺序

```bash
export MYFUND_ALLOW_PROD_DB_NAME=1
export MYFUND_DBA_HOST=<prod-host>
export MYFUND_DBA_USER=<dba-user>
export MYFUND_DBA_PASSWORD=<from-secret-store>
export MYFUND_DBA_NAME=myfund

.venv/bin/python scripts/migrate_schema.py --dry-run
.venv/bin/python scripts/migrate_schema.py
.venv/bin/python scripts/migrate_schema.py --verify-only
```

只有 `--verify-only` 返回 0 后才发布新应用。不要用生产服务账号执行迁移，也不要在发布脚本中加入 DROP/TRUNCATE。

应用发布后按顺序检查：

1. `/api/health` 正常，旧自动化列表、详情和运行不受影响。
2. 用测试用户创建 portfolio，重复同一 request ID 得到幂等结果；不同载荷返回 409。
3. 创建带 evaluation contract 的自动化，确认 task 返回 strategy/revision ID。
4. 绑定 portfolio 并执行一次，确认 `automation_run` 的四个关联字段非空，按 horizons 生成评估项。
5. 跨用户读取 portfolio、strategy、evaluation 均返回 404。

历史任务不在启动时做全库写入。用户可调用 `POST /api/strategies/import/automations` 幂等导入自己的任务；也会在任务下次修改或运行时惰性投影。

## 5. 回滚

- 应用回滚：直接回滚应用版本；保留新增表、列和索引。旧版本 SQL 使用显式旧列，不受新增列影响。
- schema 回滚：正常情况下不执行。删除新表/列会破坏审计数据，必须另开变更单、先导出并验证备份后处理。
- 某个新 API 异常：停止调用新 API，不影响旧自动化；不要通过删除 schema 作为功能开关。
- 迁移中断：重新运行 `migrate_schema.py`。脚本按 information_schema 幂等判断，不重建已有表、不覆盖已有数据。

## 6. 当前限制

- 本仓库本轮环境没有可用的本机 MySQL 实例，因此只完成了 SQLite 全量回归、MySQL DDL/方言静态校验和迁移脚本加固；上线前必须在 MySQL 8 测试库执行本手册第 3 节。
- `strategy_evaluation` 当前是评估数据面，不包含自动行情对齐 worker；完成结果必须来自后续可信 evaluator 或显式人工录入。
- 任务脚本仍在宿主进程权限边界下运行。开放第三方策略代码前必须完成容器/微虚机隔离。
