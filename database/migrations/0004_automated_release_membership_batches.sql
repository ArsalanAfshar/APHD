ALTER TABLE publications ADD COLUMN scheduled_at TEXT;
CREATE INDEX idx_publications_due ON publications(status, scheduled_at);
CREATE UNIQUE INDEX idx_publications_unique_schedule ON publications(scheduled_at) WHERE scheduled_at IS NOT NULL AND status='pending';

ALTER TABLE discovery_url_candidates ADD COLUMN batch_id INTEGER;
ALTER TABLE discovery_url_candidates ADD COLUMN outcome TEXT;
ALTER TABLE discovery_url_candidates ADD COLUMN outcome_reason TEXT;
ALTER TABLE discovery_url_candidates ADD COLUMN media_id INTEGER;
CREATE INDEX idx_discovery_candidates_batch ON discovery_url_candidates(batch_id, status);

CREATE TABLE discovery_batches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  requested_urls INTEGER NOT NULL,
  accepted_urls INTEGER NOT NULL DEFAULT 0,
  duplicate_urls INTEGER NOT NULL DEFAULT 0,
  denied_urls INTEGER NOT NULL DEFAULT 0,
  submitted INTEGER NOT NULL DEFAULT 0 CHECK (submitted IN (0, 1)),
  notification_sent INTEGER NOT NULL DEFAULT 0 CHECK (notification_sent IN (0, 1)),
  status TEXT NOT NULL DEFAULT 'submitting' CHECK (status IN ('submitting', 'queued', 'complete')),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  completed_at TEXT
);

CREATE TABLE pending_membership_checks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  telegram_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id),
  access_token_id INTEGER NOT NULL REFERENCES access_tokens(id),
  expires_at TEXT NOT NULL,
  consumed_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_pending_membership_expiry ON pending_membership_checks(expires_at, consumed_at);

CREATE TABLE broadcast_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  message_text TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'sending', 'complete')),
  total_recipients INTEGER NOT NULL DEFAULT 0,
  sent_count INTEGER NOT NULL DEFAULT 0,
  failed_count INTEGER NOT NULL DEFAULT 0,
  created_by INTEGER NOT NULL REFERENCES admins(telegram_user_id),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  completed_at TEXT
);
CREATE TABLE broadcast_recipients (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  broadcast_id INTEGER NOT NULL REFERENCES broadcast_jobs(id),
  telegram_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id),
  status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'sending', 'sent', 'failed')),
  attempts INTEGER NOT NULL DEFAULT 0,
  lease_until TEXT,
  last_error TEXT,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (broadcast_id, telegram_user_id)
);
CREATE INDEX idx_broadcast_recipient_queue ON broadcast_recipients(broadcast_id, status, id);

INSERT INTO system_settings (key, value_json) VALUES ('publish_times', '["12:00","15:00","18:00","21:00","00:00"]')
  ON CONFLICT(key) DO NOTHING;

-- Public-channel links must work for multiple viewers; per-user rate limits remain enforced.
UPDATE system_settings SET value_json='true', updated_at=CURRENT_TIMESTAMP WHERE key='reusable_tokens';
UPDATE access_tokens SET reusable=1 WHERE revoked_at IS NULL
  AND media_id IN (SELECT id FROM media WHERE status='published');
