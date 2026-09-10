-- Extend screen_badcase from stock-screen-only telemetry to harness-wide failures.
-- MySQL 8 / MariaDB compatible.
--
-- 执行方式(分步 DDL,仅需表 ALTER 权限;生产 myfund 账号无 CREATE ROUTINE 权限,
-- 故不使用存储过程版本。执行前可先跑本文件末尾的检查语句确认幂等状态)。
--
-- 已执行记录: 2026-09-10 生产库 myfund(mysql 8.0.30-txsql)  执行人: 财富顾问小马(agim)
--   列 tool 已加、21 行历史数据回填 stock_screen、两个 CHECK 已扩展、索引已建

-- 1) 新增工具维度列(如已存在会报 1060,可跳过)
ALTER TABLE screen_badcase
    ADD COLUMN tool VARCHAR(64) NULL AFTER created_at;

-- 2) 历史行回填(旧体系全是选股工具)
UPDATE screen_badcase SET tool = 'stock_screen' WHERE tool IS NULL;

-- 3) 扩展 stage 枚举: 新增 tool_call / upstream_io
--    约束原名 screen_badcase_chk_2(如已改过,先按末尾检查语句取当前名)
ALTER TABLE screen_badcase DROP CHECK screen_badcase_chk_2;
ALTER TABLE screen_badcase
    ADD CONSTRAINT chk_screen_badcase_stage CHECK (stage IN (
        'intent_parse', 'executor_route', 'upstream_reject', 'empty_result',
        'tool_call', 'upstream_io'
    ));

-- 4) 扩展 fail_code 枚举: 新增 tool_exception / upstream_* 四码
--    约束原名 screen_badcase_chk_3
ALTER TABLE screen_badcase DROP CHECK screen_badcase_chk_3;
ALTER TABLE screen_badcase
    ADD CONSTRAINT chk_screen_badcase_fail_code CHECK (fail_code IN (
        'intent_unknown', 'field_unsupported', 'value_out_of_range',
        'composite_untranslatable', 'upstream_reject', 'empty_result',
        'policy_blocked', 'tool_exception', 'upstream_unreachable',
        'upstream_timeout', 'upstream_http_error'
    ));

-- 5) 工具维度索引
ALTER TABLE screen_badcase
    ADD INDEX idx_screen_badcase_tool_created (tool, created_at);

-- 幂等/回滚检查语句(只读):
--   SHOW COLUMNS FROM screen_badcase LIKE 'tool';
--   SELECT CONSTRAINT_NAME, CHECK_CLAUSE FROM INFORMATION_SCHEMA.CHECK_CONSTRAINTS
--     WHERE CONSTRAINT_SCHEMA = DATABASE() AND CONSTRAINT_NAME LIKE '%screen_badcase%';
--   SELECT tool, COUNT(*) FROM screen_badcase GROUP BY tool;
-- 回滚: DROP INDEX idx_screen_badcase_tool_created; 恢复旧 CHECK 定义(见 git 历史),再 DROP COLUMN tool。
