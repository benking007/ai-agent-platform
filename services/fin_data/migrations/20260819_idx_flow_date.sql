-- P2-10: flow_dragon_tiger(trade_date) / flow_popularity(date) 日期查询索引
-- MySQL 8 无可靠 CREATE INDEX IF NOT EXISTS：先查 information_schema 再 CREATE。
-- 幂等由 scripts/ensure_flow_date_indexes.py 保证，勿对已存在索引重复执行裸 CREATE。
-- 下列 CREATE 保持注释，不直接执行（跳过）；单库前缀表由 Python 脚本补索引。

-- CREATE INDEX idx_dragon_tiger_trade_date ON `flow_dragon_tiger` (`trade_date`);
-- CREATE INDEX idx_popularity_date ON `flow_popularity` (`date`);
