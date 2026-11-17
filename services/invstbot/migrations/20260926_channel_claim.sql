CREATE TABLE IF NOT EXISTS ext_install_claim (
  install_id    VARBINARY(160) NOT NULL,
  owner_user_id BIGINT NOT NULL,
  claimed_at    DATETIME NOT NULL,
  PRIMARY KEY (install_id),
  KEY idx_install_claim_owner (owner_user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ext_claim_code (
  code_hash       CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  owner_user_id   BIGINT NOT NULL,
  created_at      DATETIME NOT NULL,
  expires_at      DATETIME NOT NULL,
  used_at         DATETIME NULL,
  used_install_id VARBINARY(160) NULL,
  revoked_at      DATETIME NULL,
  PRIMARY KEY (code_hash),
  KEY idx_claim_code_owner (owner_user_id),
  KEY idx_claim_code_expiry (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ext_claim_rate (
  bucket_key   CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  window_start BIGINT NOT NULL,
  attempts     INT NOT NULL DEFAULT 0,
  PRIMARY KEY (bucket_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
