-- P3：通用 agent（peer_bot）复用同一套专家投递模型。
-- MySQL 8.0-safe: additive ADD COLUMN。
--
-- 配置（无新后台）：
--   mybot.delivery_peer_bot_id = 同用户另一个 mybot.id
--   空 / 未设 → 仍投递麦复AI专家（kind=myfund_expert）
--
-- 名录：
--   kind=myfund_expert 平台一行（ensure 种入）
--   kind=peer_bot:{bot_id} 每个目标 bot 一行（UNIQUE(kind) 仍在）
--   API 出站 kind 一律是 peer_bot；owner_user_id / ref_bot_id 标归属
--   peer 默认不跨用户可见
--
-- open_url 约定：
--   myfund_expert → https://myfund.work/?expert_call_id=…&session_id=mybot:…
--   peer_bot     → {MYBOT_WEB_PUBLIC_ORIGIN}/{bot_id}
--                 默认 https://bot.myfund.work/{id}（mybot-web /:id）
--                 不发明工作台，不带 expert_call_id

ALTER TABLE mybot ADD COLUMN delivery_peer_bot_id BIGINT NULL;

ALTER TABLE mybot_agent ADD COLUMN owner_user_id BIGINT NULL;
ALTER TABLE mybot_agent ADD COLUMN ref_bot_id BIGINT NULL;
