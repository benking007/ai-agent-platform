-- 把盯盘配额和 QQ/飞书绑定从渠道安装表拆到盯盘自己的表。
-- 只用于仍带这些列的旧库。新库由 schema_mysql 直接建成拆分后的形状，不要再执行 DROP。
CREATE TABLE IF NOT EXISTS ext_watch_install (
  install_id       VARCHAR(40)  NOT NULL,
  quota_watch      INT          NOT NULL DEFAULT 10,
  qq_app_id        VARCHAR(128) NULL,
  qq_secret_enc    TEXT         NULL,
  qq_user_openid   VARCHAR(255) NULL,
  qq_bind_task_id  VARCHAR(255) NULL,
  qq_bind_key      TEXT         NULL,
  fs_app_id        VARCHAR(128) NULL,
  fs_secret_enc    TEXT         NULL,
  fs_user_openid   VARCHAR(255) NULL,
  fs_bind_device_code TEXT      NULL,
  PRIMARY KEY (install_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT INTO ext_watch_install (
  install_id, quota_watch,
  qq_app_id, qq_secret_enc, qq_user_openid, qq_bind_task_id, qq_bind_key,
  fs_app_id, fs_secret_enc, fs_user_openid, fs_bind_device_code
)
SELECT
  install_id, quota_watch,
  qq_app_id, qq_secret_enc, qq_user_openid, qq_bind_task_id, qq_bind_key,
  fs_app_id, fs_secret_enc, fs_user_openid, fs_bind_device_code
FROM ext_install
ON DUPLICATE KEY UPDATE install_id = VALUES(install_id);

ALTER TABLE ext_install
  DROP COLUMN quota_watch,
  DROP COLUMN qq_app_id,
  DROP COLUMN qq_secret_enc,
  DROP COLUMN qq_user_openid,
  DROP COLUMN qq_bind_task_id,
  DROP COLUMN qq_bind_key,
  DROP COLUMN fs_app_id,
  DROP COLUMN fs_secret_enc,
  DROP COLUMN fs_user_openid,
  DROP COLUMN fs_bind_device_code;
