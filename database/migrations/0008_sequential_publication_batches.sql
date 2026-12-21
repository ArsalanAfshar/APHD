CREATE TABLE publication_batches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  status TEXT NOT NULL DEFAULT 'preparing'
    CHECK (status IN ('preparing', 'running', 'completed', 'failed')),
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
CREATE UNIQUE INDEX idx_one_active_publication_batch
  ON publication_batches(status) WHERE status IN ('preparing', 'running');
CREATE TABLE publication_batch_items (
  batch_id INTEGER NOT NULL REFERENCES publication_batches(id),
  media_id INTEGER NOT NULL REFERENCES media(id),
  status TEXT NOT NULL DEFAULT 'queued'
    CHECK (status IN ('queued', 'running', 'published', 'failed', 'uncertain')),
  error_text TEXT,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (batch_id, media_id)
);
CREATE INDEX idx_publication_batch_items_queue
  ON publication_batch_items(batch_id, status, media_id);
