# 存量时间语义迁移（UTC 化回填）— 供 DBA/用户决策，未执行

关联提交：c222bb5（normalize internal timestamps to UTC）。生产库只读约束下本迁移**不自动执行**，由用户决定。

## 背景
- 旧代码：MySQL 会话固定 +08:00，应用写入 naive 本地时间串（Asia/Shanghai 墙上时间）。
- 新代码：内部统一 aware UTC，MySQL/SQLite 会话 UTC，响应层按 Asia/Shanghai 真实转换。
- 存量行若按 UTC 解释会整体偏移 -8 小时（读取/排序/告警时间错 8h）。

## 影响面盘点（information_schema，库 myfund）
### A. DATETIME/TIMESTAMP 列（10 列，值语义=旧 +08:00 墙上时间）
| 表 | 列 |
|---|---|
| chat_job | created_at / completed_at / heartbeat_at |
| chat_gate_config | updated_at |
| chat_gate_config_audit | changed_at |
| agent_prompt_templates | created_at / updated_at |
| automation_config | updated_at |
| notification_outbox | next_attempt_at |
| automation_task | exec_lease_until |

### B. VARCHAR 时间字符串列（automation_task/automation_run 多数时间字段等，无 DB 类型语义）
- 应用层已按旧值=Asia/Shanghai 墙上解释兼容（与 JSONL v1 同策略）；若发现仍偏移 8h，需在解析层统一（不在本 SQL 范围）。

## 可选迁移（A 类，如需执行）
方案：将存量值视作 '+08:00' 墙上时间转 UTC 存储；应用已按 UTC 写。
```sql
-- 建议逐表分批，先小表/先备份。示例（chat_job）：
-- UPDATE chat_job SET created_at=CONVERT_TZ(created_at,'+08:00','+00:00'),
--   completed_at=CONVERT_TZ(completed_at,'+08:00','+00:00'),
--   heartbeat_at=CONVERT_TZ(heartbeat_at,'+08:00','+00:00')
--   WHERE created_at IS NOT NULL;
```
回滚：`CONVERT_TZ(col,'+00:00','+08:00')` 反向执行。

## 风险
- CONVERT_TZ 依赖 mysql.time_zone 表；无时区表时用 `DATE_SUB(col, INTERVAL 8 HOUR)` 等价。
- 若某列实际已存 UTC（新代码已写入的行），不能整表转换——需按 created_at/版本边界切分（例如只转 2026-09-06 前、或按 id 段先小批验证）。
- 建议：先小批（LIMIT 1000）验证读取正确，再全量。
