-- Compact bot icon config for mybot-web glass rail avatars.
-- JSON object, typically {"shape":"circle","color":"#F97316"}.
-- shape: circle | rounded | pill | bean | squircle | soft-square
-- color: #RRGGBB
-- Empty / NULL → client derives a deterministic fallback from bot id/name.
-- MySQL 8.0-safe: additive ADD COLUMN. Does not touch routing / Jev / HistoryPack.

ALTER TABLE mybot ADD COLUMN icon VARCHAR(191) NULL;
