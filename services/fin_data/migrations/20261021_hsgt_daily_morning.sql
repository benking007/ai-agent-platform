-- 南向资金 hsgt_daily：ggt_daily 在当日 17:30 尚未发布，调度改到下一工作日 08:20。
-- APScheduler（0=周一）：`20 8 * * 0-4` = 周一至周五 08:20。不要写成 1-5（那是周二至周六）。
--
-- 只改 source_id = 'hsgt_daily' 的 cron_expr / label。不改 enabled，不改其他任务，
-- 也不碰 a_eod_bundle / FIN_DATA_A_SHARE_QUOTE_DAILY_READ。
--
-- 新代码进程启动时，cron/cron_store.py 的 init_cron_tables() 会按
-- BUILTIN_CRON_TASKS 把同一行写成同样的表达式。本脚本给「先改库、或想在
-- 重启前核对」留一条幂等 UPDATE。
--
-- 顺序：先部署含新 BUILTIN_CRON_TASKS 的代码，再执行本 SQL，或直接重启 fin-data。
-- 若旧代码进程还在，先执行本 SQL，下次旧进程启动会把表达式写回 `30 17 * * 0-4`。
-- updated_at 用数据库会话时区；应用种子写入的是北京时间 ISO 字符串。

UPDATE `cron_tasks`
SET `cron_expr` = '20 8 * * 0-4',
    `label` = '南向资金增量入库（工作日 08:20）',
    `updated_at` = DATE_FORMAT(NOW(), '%Y-%m-%dT%H:%i:%S+08:00')
WHERE `source_id` = 'hsgt_daily'
  AND `cron_expr` <> '20 8 * * 0-4';
