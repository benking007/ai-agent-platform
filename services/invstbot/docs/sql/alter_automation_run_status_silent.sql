-- 为 automation_run.status 增加 'silent'（任务包未命中，非成功）。
-- 由父代理在维护窗口执行；本改动的应用代码禁止直接 ALTER 生产库。
-- 在执行前：先查约束名，再 DROP / ADD。未执行时，应用会把 silent 回退写入 failed。

-- 1) 查看现有 CHECK 名称
SELECT CONSTRAINT_NAME, CHECK_CLAUSE
FROM information_schema.CHECK_CONSTRAINTS
WHERE CONSTRAINT_SCHEMA = DATABASE()
  AND CONSTRAINT_NAME IN (
    SELECT CONSTRAINT_NAME
    FROM information_schema.TABLE_CONSTRAINTS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automation_run'
      AND CONSTRAINT_TYPE = 'CHECK'
  );

-- 2) 替换下列 <CHECK_NAME> 后执行（MySQL 8.0.16+）
-- ALTER TABLE automation_run DROP CHECK <CHECK_NAME>;
-- ALTER TABLE automation_run
--   ADD CONSTRAINT automation_run_status_chk
--   CHECK (status IN (
--     'success','failed','running','waiting_user',
--     'waiting_proposal','confirmed','silent'
--   ));

-- 若 information_schema 查不到名称（旧库无 CHECK），可跳过本文件：
-- 应用写入 silent 会直接成功。
