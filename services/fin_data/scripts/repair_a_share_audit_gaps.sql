-- 只读。不会随部署自动执行。
-- 这是按审计代码看 PARTIAL，不是按日对 mirror 和主表。
-- 按日键差用 scripts/reconcile_a_share_daily_gap.sql。
-- 本脚本默认 dry-run。写入复用 write_canonical_rows，不推进 ALL 水位：
--   python3 scripts/repair_a_share_audit_gaps.py --days 15
--   python3 scripts/repair_a_share_audit_gaps.py --days 15 --apply --confirm REPAIR_AUDIT_CODES
-- 收口：actionable=0。仍未映射的代码保持 PARTIAL，等主数据出现后再跑。
-- 不修改 core_instruments，不打开 a_eod_bundle。

SELECT id, source_key, canonical_table, skipped_count, error_message, created_at
  FROM shadow_write_audit
 WHERE status = 'PARTIAL'
   AND source_key IN ('a_daily', 'a_daily_basic', 'adj_factor')
   AND error_message LIKE '%could not be mapped/normalized%'
   AND created_at >= UTC_TIMESTAMP() - INTERVAL 15 DAY
 ORDER BY id;
