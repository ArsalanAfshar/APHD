PRAGMA foreign_keys = ON;

CREATE TABLE admins (
  telegram_user_id INTEGER PRIMARY KEY,
  enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE users (
  telegram_user_id INTEGER PRIMARY KEY,
  username TEXT,
  first_name TEXT,
  last_name TEXT,
  blocked INTEGER NOT NULL DEFAULT 0 CHECK (blocked IN (0, 1)),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_seen_at TEXT
);

CREATE TABLE categories (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  slug TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE sources (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  adapter_key TEXT NOT NULL,
  creator_id TEXT NOT NULL,
  display_name TEXT NOT NULL,
  authorization_basis TEXT NOT NULL,
  redistribution_confirmed INTEGER NOT NULL DEFAULT 0 CHECK (redistribution_confirmed IN (0, 1)),
  enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (adapter_key, creator_id)
);

CREATE TABLE media (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id INTEGER NOT NULL REFERENCES sources(id),
  category_id INTEGER REFERENCES categories(id),
  external_id TEXT NOT NULL,
  canonical_url TEXT NOT NULL,
  title TEXT NOT NULL,
  description TEXT,
  creator_id TEXT NOT NULL,
  published_at TEXT,
  duration_seconds INTEGER,
  quality TEXT,
  thumbnail_url TEXT,
  mime_type TEXT,
  byte_size INTEGER,
  sha256 TEXT,
  score REAL NOT NULL DEFAULT 0,
  metadata_json TEXT NOT NULL DEFAULT '{}',
  storage_transport TEXT CHECK (storage_transport IN ('bot_api', 'mtproto')),
  telegram_storage_chat_id INTEGER,
  telegram_storage_message_id INTEGER,
  telegram_file_id TEXT,
  status TEXT NOT NULL DEFAULT 'discovered'
    CHECK (status IN ('discovered', 'approved', 'downloading', 'ready', 'publishing', 'published', 'publication_uncertain', 'rejected', 'failed', 'archived')),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (source_id, external_id)
);

CREATE TABLE access_tokens (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  media_id INTEGER NOT NULL REFERENCES media(id),
  token_hash TEXT NOT NULL UNIQUE,
  token_ciphertext TEXT NOT NULL,
  expires_at TEXT,
  reusable INTEGER NOT NULL DEFAULT 0 CHECK (reusable IN (0, 1)),
  max_uses INTEGER,
  use_count INTEGER NOT NULL DEFAULT 0,
  revoked_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE publications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  media_id INTEGER NOT NULL REFERENCES media(id),
  channel_id INTEGER NOT NULL,
  telegram_message_id INTEGER,
  caption_sync_attempts INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'published', 'failed', 'uncertain', 'deleted')),
  caption TEXT,
  published_at TEXT,
  error_text TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (channel_id, telegram_message_id)
);

CREATE TABLE publication_batches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  status TEXT NOT NULL DEFAULT 'preparing' CHECK (status IN ('preparing', 'running', 'completed', 'failed')),
  total_count INTEGER NOT NULL DEFAULT 0,
  published_count INTEGER NOT NULL DEFAULT 0,
  failed_count INTEGER NOT NULL DEFAULT 0,
  current_media_id INTEGER,
  lease_until TEXT,
  progress_chat_id INTEGER,
  progress_message_id INTEGER,
  created_by INTEGER REFERENCES admins(telegram_user_id),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  completed_at TEXT
);
CREATE UNIQUE INDEX idx_one_active_publication_batch ON publication_batches(status) WHERE status IN ('preparing', 'running');
CREATE TABLE publication_batch_items (
  batch_id INTEGER NOT NULL REFERENCES publication_batches(id),
  media_id INTEGER NOT NULL REFERENCES media(id),
  status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'published', 'failed', 'uncertain')),
  error_text TEXT,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (batch_id, media_id)
);
CREATE INDEX idx_publication_batch_items_queue ON publication_batch_items(batch_id, status, media_id);

CREATE TABLE delivery_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  idempotency_key TEXT NOT NULL UNIQUE,
  telegram_update_id INTEGER UNIQUE,
  user_telegram_id INTEGER NOT NULL REFERENCES users(telegram_user_id),
  media_id INTEGER NOT NULL REFERENCES media(id),
  access_token_id INTEGER NOT NULL REFERENCES access_tokens(id),
  mtproto_request_message_id INTEGER,
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending', 'sending', 'sent', 'failed', 'uncertain', 'denied')),
  telegram_message_id INTEGER,
  send_lease_until TEXT,
  next_attempt_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  completed_at TEXT,
  error_text TEXT
);

CREATE TABLE deletion_tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  delivery_request_id INTEGER NOT NULL UNIQUE REFERENCES delivery_requests(id),
  idempotency_key TEXT NOT NULL UNIQUE,
  chat_id INTEGER NOT NULL,
  message_id INTEGER NOT NULL,
  run_at TEXT NOT NULL,
  next_attempt_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled', 'leased', 'deleted', 'dead')),
  attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 10,
  lease_until TEXT,
  last_error TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  idempotency_key TEXT NOT NULL UNIQUE,
  media_id INTEGER REFERENCES media(id),
  transport TEXT CHECK (transport IS NULL OR transport IN ('bot_api', 'mtproto')),
  status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'dead')),
  attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 5,
  available_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  lease_until TEXT,
  payload_json TEXT NOT NULL DEFAULT '{}',
  last_error TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE system_settings (
  key TEXT PRIMARY KEY,
  value_json TEXT NOT NULL,
  updated_by INTEGER REFERENCES admins(telegram_user_id),
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE audit_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_telegram_user_id INTEGER,
  event_type TEXT NOT NULL,
  subject_type TEXT,
  subject_id TEXT,
  details_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE processed_updates (
  telegram_update_id INTEGER PRIMARY KEY,
  received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_media_status_created ON media(status, created_at);
CREATE INDEX idx_media_sha256 ON media(sha256);
CREATE INDEX idx_media_source_external ON media(source_id, external_id);
CREATE INDEX idx_tokens_media ON access_tokens(media_id);
CREATE INDEX idx_tokens_expiry ON access_tokens(expires_at);
CREATE INDEX idx_publications_status ON publications(status, created_at);
CREATE INDEX idx_delivery_user_time ON delivery_requests(user_telegram_id, requested_at);
CREATE INDEX idx_delivery_status_lease ON delivery_requests(status, send_lease_until);
CREATE INDEX idx_delivery_token_user_status ON delivery_requests(access_token_id, user_telegram_id, status);
CREATE INDEX idx_deletion_due ON deletion_tasks(status, next_attempt_at);
CREATE INDEX idx_deletion_lease ON deletion_tasks(status, lease_until);
CREATE INDEX idx_jobs_status_available ON jobs(status, available_at);
CREATE INDEX idx_jobs_lease ON jobs(status, lease_until);
CREATE INDEX idx_audit_created ON audit_logs(created_at);
CREATE INDEX idx_media_storage_message ON media(telegram_storage_chat_id, telegram_storage_message_id);

INSERT INTO categories (slug, name) VALUES ('general', 'General');
INSERT INTO system_settings (key, value_json) VALUES
  ('system_enabled', 'true'),
  ('manual_approval', 'false'),
  ('publishing_paused', 'false'),
  ('preview_enabled', 'true'),
  ('private_delivery_enabled', 'true'),
  ('deletion_seconds', '20'),
  ('token_ttl_seconds', '2592000'),
  ('max_requests_per_hour', '5'),
  ('reusable_tokens', 'false'),
  ('allow_repeat_media', 'false'),
  ('max_media_bytes', '419430400'),
  ('publication_mode', '"immediate"'),
  ('caption_sync_pending', 'true');
