-- cron_tasks 内置任务跟踪列 + cron_logs 外键 ON DELETE CASCADE（MySQL 8）。
--
-- fin-data 启动时 cron/cron_store.py 的 init_cron_tables() 会自动做同样的事（幂等）。
-- 运行账号没有 ALTER 权限时它只告警跳过：此时内置任务只补缺、不跟进新定义，
-- delete_task 仍会先删日志再删任务。由 DBA 执行本脚本即可补齐。
--
-- 不改任何已有行。builtin_key / builtin_seed_hash 由下一次启动的 seed 填写：
-- 与当前内置定义一致的行视为「运维没改过」，以后随代码更新 label / cron_expr；
-- 不一致的行视为运维改过，永久保留。enabled 永不被 seed 修改。

-- 1. 跟踪列。已存在会报 1060 Duplicate column，可忽略。
ALTER TABLE `cron_tasks`
    ADD COLUMN `builtin_key` VARCHAR(512) NULL,
    ADD COLUMN `builtin_seed_hash` VARCHAR(512) NULL;

-- 2. 查当前外键名与删除规则。DELETE_RULE 已是 CASCADE 就跳过第 3 步。
SELECT CONSTRAINT_NAME, DELETE_RULE
FROM information_schema.REFERENTIAL_CONSTRAINTS
WHERE CONSTRAINT_SCHEMA = DATABASE()
  AND TABLE_NAME = 'cron_logs'
  AND REFERENCED_TABLE_NAME = 'cron_tasks';

-- 3. 把第 2 步查到的名字（通常是 cron_logs_ibfk_1）填进 DROP。
--    关掉外键检查才能 INPLACE，否则 cron_logs 会整表 COPY 重建。
SET SESSION foreign_key_checks = 0;
ALTER TABLE `cron_logs`
    DROP FOREIGN KEY `cron_logs_ibfk_1`,
    ADD CONSTRAINT `fk_cron_logs_task_id` FOREIGN KEY (`task_id`)
        REFERENCES `cron_tasks` (`id`) ON DELETE CASCADE,
    ALGORITHM=INPLACE;
SET SESSION foreign_key_checks = 1;
