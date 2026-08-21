-- 债券曲线信用债列（幂等由 apply 脚本按列跳过）
-- 2026-08-21：国开 10Y / 中票AAA 10Y / 中票AA+ 5Y / 中票AA 5Y
-- 列名对应期限；官网未发布该期限则存 NULL，不挪到其他期限列

ALTER TABLE `bond_curve_daily`
  ADD COLUMN `cn_cdb_10y` DECIMAL(6,4) NULL COMMENT '国开到期 10Y %',
  ADD COLUMN `cn_mtn_aaa_10y` DECIMAL(6,4) NULL COMMENT '中票AAA到期 10Y %',
  ADD COLUMN `cn_mtn_aaplus_5y` DECIMAL(6,4) NULL COMMENT '中票AA+到期 5Y %',
  ADD COLUMN `cn_mtn_aa_5y` DECIMAL(6,4) NULL COMMENT '中票AA到期 5Y %';
