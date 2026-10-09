-- 并发预留：跑前 reserved += estimate，终态释放。老库缺列时预估退回裸余额。
-- MySQL 8 / MariaDB compatible, additive, and safe to re-run.

ALTER TABLE user_point_account
    ADD COLUMN reserved BIGINT NOT NULL DEFAULT 0;
