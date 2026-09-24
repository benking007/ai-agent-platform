-- Install 独立扫码绑定；应用密钥及临时绑定凭据使用 enc:v1: 加密。
ALTER TABLE ext_install
  ADD COLUMN qq_app_id VARCHAR(128) NULL,
  ADD COLUMN qq_secret_enc TEXT NULL,
  ADD COLUMN qq_user_openid VARCHAR(255) NULL,
  ADD COLUMN qq_bind_task_id VARCHAR(255) NULL,
  ADD COLUMN qq_bind_key TEXT NULL,
  ADD COLUMN fs_app_id VARCHAR(128) NULL,
  ADD COLUMN fs_secret_enc TEXT NULL,
  ADD COLUMN fs_user_openid VARCHAR(255) NULL,
  ADD COLUMN fs_bind_device_code TEXT NULL;
