-- 为 automation_run.status 增加 'insufficient_points'（余额低于预估，未执行、未扣费）。
-- 新建库已由 app/schema_mysql.py 包含该状态。既有库在服务启动时由
-- init_db → workflow_signal_schema.migrate_mysql 幂等放宽；本文件给没有 DDL
-- 权限的服务账号预备手工步骤。应用代码不会直接 ALTER 生产库。
-- VARCHAR(32) 放得下该值（20 个字符），不必改列宽。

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

-- 2) 若 CHECK_CLAUSE 已含 insufficient_points，跳过。否则替换 <STATUS_CHECK_NAME>
--    后执行（MySQL 8.0.16+）。
-- ALTER TABLE automation_run DROP CHECK <STATUS_CHECK_NAME>;
-- ALTER TABLE automation_run
--   ADD CONSTRAINT automation_run_status_chk
--   CHECK (status IN (
--     'success','partial','failed','running','waiting_user',
--     'waiting_proposal','confirmed','silent','no_hit','insufficient_points'
--   ));

-- MariaDB 的列内联 CHECK 常命名为 status，可改为重新声明列：
-- ALTER TABLE automation_run
--   MODIFY COLUMN status VARCHAR(32) NOT NULL CHECK (status IN (
--     'success','partial','failed','running','waiting_user',
--     'waiting_proposal','confirmed','silent','no_hit','insufficient_points'
--   ));

-- 3) 验证能写入后再部署会写 insufficient_points 的应用版本：
-- INSERT 不必做；对一条测试行 UPDATE status = 'insufficient_points' 后改回即可。
