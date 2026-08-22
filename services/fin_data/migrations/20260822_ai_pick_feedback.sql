-- AI 选基用户反馈（幂等 CREATE IF NOT EXISTS）
-- 2026-08-22：👍/👎/换一批落 fin-data 自有库，不写 ifund

CREATE TABLE IF NOT EXISTS `ai_pick_feedback` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `q` VARCHAR(200) NOT NULL COMMENT '用户原话',
  `constraints` JSON NULL COMMENT '当时解析出的约束',
  `candidates_top` JSON NULL COMMENT '当时 top5 的 code+score，供分析',
  `action` VARCHAR(16) NOT NULL COMMENT 'like|dislike|reshuffle',
  `fund_code` VARCHAR(10) NULL COMMENT 'like/dislike 时指定',
  `picked_at` DATETIME NOT NULL COMMENT '对应选基结果时间',
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '写入时间',
  PRIMARY KEY (`id`),
  KEY `idx_ai_pick_feedback_q` (`q`),
  KEY `idx_ai_pick_feedback_picked_at` (`picked_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='AI 选基用户反馈';
