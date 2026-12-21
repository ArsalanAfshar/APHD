-- New uploads publish immediately by default; scheduled release remains configurable in the bot.
INSERT INTO system_settings (key, value_json) VALUES ('manual_approval', 'false')
  ON CONFLICT(key) DO UPDATE SET value_json='false', updated_at=CURRENT_TIMESTAMP;
INSERT INTO system_settings (key, value_json) VALUES ('publication_mode', '"immediate"')
  ON CONFLICT(key) DO NOTHING;
INSERT INTO system_settings (key, value_json) VALUES ('caption_sync_pending', 'true')
  ON CONFLICT(key) DO NOTHING;
ALTER TABLE publications ADD COLUMN caption_sync_attempts INTEGER NOT NULL DEFAULT 0;
