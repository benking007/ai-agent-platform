-- 为 automation_run.status 增加 'partial'（已产出可用报告，但仍有未满足条件）。
-- 由父代理在维护窗口以 DBA 账号执行；应用服务不得直接 ALTER 生产库。
-- 新建库已由 app/schema_mysql.py 包含该状态，本文件只用于升级既有库。

-- 1) 查看 status CHECK 的现有约束名。
SELECT tc.CONSTRAINT_NAME, cc.CHECK_CLAUSE
FROM information_schema.TABLE_CONSTRAINTS tc
JOIN information_schema.CHECK_CONSTRAINTS cc
  ON cc.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA
 AND cc.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
WHERE tc.TABLE_SCHEMA = DATABASE()
  AND tc.TABLE_NAME = 'automation_run'
  AND tc.CONSTRAINT_TYPE = 'CHECK'
  AND LOWER(cc.CHECK_CLAUSE) LIKE '%status%';

-- 2) 替换 <STATUS_CHECK_NAME> 后执行（MySQL 8.0.16+）。
-- ALTER TABLE automation_run DROP CHECK <STATUS_CHECK_NAME>;
-- ALTER TABLE automation_run
--   ADD CONSTRAINT automation_run_status_chk
--   CHECK (status IN (
--     'success','partial','failed','running','waiting_user',
--     'waiting_proposal','confirmed','silent'
--   ));

-- MariaDB 的列内联 CHECK 常命名为 status，可先尝试重新声明列：
-- ALTER TABLE automation_run
--   MODIFY COLUMN status VARCHAR(32) NOT NULL CHECK (status IN (
--     'success','partial','failed','running','waiting_user',
--     'waiting_proposal','confirmed','silent'
--   ));

-- 3) 验证约束内容后再部署会写入 partial 的应用版本。
