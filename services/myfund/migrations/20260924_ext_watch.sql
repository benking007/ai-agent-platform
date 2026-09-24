CREATE TABLE IF NOT EXISTS ext_install (
  install_id       VARCHAR(40)  NOT NULL,
  secret_hash      CHAR(64)     NOT NULL,
  display_name     VARCHAR(64)  NULL,
  notify_default   JSON         NULL,
  status           VARCHAR(16)  NOT NULL DEFAULT 'active',
  quota_watch      INT          NOT NULL DEFAULT 10,
  created_at       VARCHAR(32)  NOT NULL,
  last_seen_at     VARCHAR(32)  NULL,
  PRIMARY KEY (install_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ext_watch (
  watch_id           VARCHAR(40)  NOT NULL,
  install_id         VARCHAR(40)  NOT NULL,
  client_ref         VARCHAR(64)  NULL,
  symbol             VARCHAR(32)  NOT NULL,
  market             VARCHAR(16)  NOT NULL DEFAULT 'A',
  condition_json     JSON         NOT NULL,
  condition_text     VARCHAR(255) NOT NULL,
  notify_json        JSON         NOT NULL,
  status             VARCHAR(16)  NOT NULL DEFAULT 'enabled',
  interval_sec       INT          NOT NULL DEFAULT 300,
  note               VARCHAR(255) NULL,
  last_checked_at    VARCHAR(32)  NULL,
  last_hit_at        VARCHAR(32)  NULL,
  hit_count          INT          NOT NULL DEFAULT 0,
  notify_count_today INT          NOT NULL DEFAULT 0,
  notify_date        VARCHAR(10)  NULL,
  created_at         VARCHAR(32)  NOT NULL,
  updated_at         VARCHAR(32)  NOT NULL,
  PRIMARY KEY (watch_id),
  UNIQUE KEY uk_install_client (install_id, client_ref),
  KEY idx_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ext_watch_event (
  id            BIGINT AUTO_INCREMENT PRIMARY KEY,
  watch_id      VARCHAR(40) NOT NULL,
  install_id    VARCHAR(40) NOT NULL,
  checked_at    VARCHAR(32) NOT NULL,
  result        VARCHAR(16) NOT NULL,   -- hit / error
  payload_json  JSON        NULL,
  notified      TINYINT     NOT NULL DEFAULT 0,
  notify_result VARCHAR(64) NULL,
  created_at    VARCHAR(32) NOT NULL,
  KEY idx_watch_time (watch_id, checked_at),
  KEY idx_install_time (install_id, checked_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
