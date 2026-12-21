ALTER TABLE pending_membership_checks ADD COLUMN action TEXT NOT NULL DEFAULT 'deliver' CHECK (action IN ('deliver', 'retry'));
ALTER TABLE pending_membership_checks ADD COLUMN delivery_request_id INTEGER REFERENCES delivery_requests(id);

CREATE TABLE sponsored_channels (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  telegram_chat_id TEXT NOT NULL,
  title TEXT NOT NULL,
  join_url TEXT NOT NULL,
  target_members INTEGER,
  expires_at TEXT,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'removed')),
  end_reason TEXT,
  created_by INTEGER NOT NULL REFERENCES admins(telegram_user_id),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  ended_at TEXT,
  CHECK ((target_members IS NULL) != (expires_at IS NULL)),
  CHECK (target_members IS NULL OR target_members > 0)
);
CREATE INDEX idx_sponsored_channels_active ON sponsored_channels(status, expires_at, id);
CREATE UNIQUE INDEX idx_sponsored_channels_unique_active ON sponsored_channels(telegram_chat_id) WHERE status='active';

CREATE TABLE sponsored_channel_members (
  sponsored_channel_id INTEGER NOT NULL REFERENCES sponsored_channels(id),
  telegram_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id),
  verified_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (sponsored_channel_id, telegram_user_id)
);
CREATE INDEX idx_sponsored_channel_members_user ON sponsored_channel_members(telegram_user_id, sponsored_channel_id);

CREATE TABLE sponsor_wizards (
  telegram_user_id INTEGER PRIMARY KEY REFERENCES admins(telegram_user_id),
  step TEXT NOT NULL CHECK (step IN ('channel', 'join_url', 'mode', 'value')),
  telegram_chat_id TEXT,
  title TEXT,
  join_url TEXT,
  mode TEXT CHECK (mode IS NULL OR mode IN ('hours', 'members')),
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
