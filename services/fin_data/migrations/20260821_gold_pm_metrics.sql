-- 贵金属快照补核心日频指标（幂等由 apply 脚本按列跳过）
-- 2026-08-21：金银比 / 伦敦金 / 伦敦银 / 美 10Y TIPS
-- 不存分位等衍生列，分位由读取端现算

ALTER TABLE `gold_pm_daily_snapshot`
  ADD COLUMN `gsr` DECIMAL(8,2) NULL COMMENT '金银比 XAU/XAG',
  ADD COLUMN `xau_usd` DECIMAL(10,2) NULL COMMENT '伦敦金 USD/oz',
  ADD COLUMN `xag_usd` DECIMAL(8,3) NULL COMMENT '伦敦银 USD/oz',
  ADD COLUMN `tips_10y` DECIMAL(6,3) NULL COMMENT '美 10Y TIPS 实际利率 %';
