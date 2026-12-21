from __future__ import annotations

import sqlite3
from pathlib import Path


ROOT = Path(__file__).parents[1]
SCHEMA = ROOT / "database" / "migrations" / "0001_initial.sql"
CAPTION_COLUMN_MIGRATION = ROOT / "database" / "migrations" / "0007_immediate_publication_caption_thumbnails.sql"
CAPTION_TEMPLATE_MIGRATION = ROOT / "database" / "migrations" / "0009_restore_publication_caption_template.sql"


def database() -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))
    return connection


def test_schema_migrates_and_contains_required_relations():
    db = database()
    required = {"admins", "users", "media", "categories", "sources", "access_tokens", "publications", "delivery_requests", "deletion_tasks", "jobs", "system_settings", "audit_logs"}
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert required <= tables
    cols = {row[1] for row in db.execute("PRAGMA table_info(deletion_tasks)")}
    assert {"status", "run_at", "next_attempt_at", "lease_until", "idempotency_key"} <= cols
    delivery_cols = {row[1] for row in db.execute("PRAGMA table_info(delivery_requests)")}
    assert "deletion_status" not in delivery_cols
    assert "delete_after" not in delivery_cols


def test_deletion_task_has_one_canonical_state_and_duplicate_guard():
    db = database()
    db.execute("INSERT INTO users (telegram_user_id) VALUES (123)")
    db.execute("INSERT INTO sources (adapter_key, creator_id, display_name, authorization_basis, redistribution_confirmed) VALUES ('pornhub','c1','c1','documented license',1)")
    db.execute("INSERT INTO media (source_id, external_id, canonical_url, title, creator_id, status) VALUES (1,'v1','https://www.pornhub.com/view_video.php?viewkey=v1','t','c1','published')")
    db.execute("INSERT INTO access_tokens (media_id,token_hash,token_ciphertext) VALUES (1,'hash','cipher')")
    db.execute("INSERT INTO delivery_requests (idempotency_key,user_telegram_id,media_id,access_token_id,status) VALUES ('once',123,1,1,'sent')")
    task = (1, "delete:1", 123, 88, "2030-01-01 00:00:20", "2030-01-01 00:00:20", "scheduled")
    db.execute("INSERT INTO deletion_tasks (delivery_request_id,idempotency_key,chat_id,message_id,run_at,next_attempt_at,status) VALUES (?,?,?,?,?,?,?)", task)
    try:
        db.execute("INSERT INTO deletion_tasks (delivery_request_id,idempotency_key,chat_id,message_id,run_at,next_attempt_at,status) VALUES (?,?,?,?,?,?,?)", (1,"duplicate",123,89,*task[4:]))
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("duplicate deletion task should be rejected")
    # Atomic compare-and-set: only one worker can acquire a scheduled task.
    first = db.execute("UPDATE deletion_tasks SET status='leased' WHERE id=1 AND status='scheduled'").rowcount
    second = db.execute("UPDATE deletion_tasks SET status='leased' WHERE id=1 AND status='scheduled'").rowcount
    assert (first, second) == (1, 0)


def test_caption_migration_restores_queued_template_and_schedules_published_edits():
    db = database()
    db.executescript(CAPTION_COLUMN_MIGRATION.read_text(encoding="utf-8"))
    db.execute("INSERT INTO categories (slug, name) VALUES ('clips', 'کلیپ')")
    db.execute("INSERT INTO sources (adapter_key, creator_id, display_name, authorization_basis, redistribution_confirmed) VALUES ('pornhub','c1','c1','documented license',1)")
    db.execute("INSERT INTO media (source_id, category_id, external_id, canonical_url, title, creator_id, status, duration_seconds) VALUES (1,2,'queued','https://www.pornhub.com/view_video.php?viewkey=q1','عنوان صف','c1','ready',3723)")
    db.execute("INSERT INTO media (source_id, category_id, external_id, canonical_url, title, creator_id, status, duration_seconds) VALUES (1,1,'posted','https://www.pornhub.com/view_video.php?viewkey=p1','عنوان قبلی','c1','published',95)")
    db.execute("INSERT INTO publications (media_id, channel_id, status, caption) VALUES (1,-100123,'pending','@Porn_Archive_18')")
    db.execute("INSERT INTO publications (media_id, channel_id, telegram_message_id, status, caption) VALUES (2,-100123,987,'published','@Porn_Archive_18')")

    db.executescript(CAPTION_TEMPLATE_MIGRATION.read_text(encoding="utf-8"))

    pending = db.execute("SELECT caption FROM publications WHERE media_id=1").fetchone()[0]
    assert pending == "عنوان صف\n\n⏱ مدت: 01:02:03\n\n📂 دسته‌بندی: کلیپ\n\n@Porn_Archive_18"
    published = db.execute("SELECT caption, caption_sync_attempts FROM publications WHERE media_id=2").fetchone()
    assert tuple(published) == (None, 0)
    assert db.execute("SELECT value_json FROM system_settings WHERE key='caption_sync_pending'").fetchone()[0] == "true"


def test_access_tokens_are_unique_and_processed_updates_are_idempotent():
    db = database()
    db.execute("INSERT INTO sources (adapter_key, creator_id, display_name, authorization_basis, redistribution_confirmed) VALUES ('pornhub','c1','c1','documented license',1)")
    db.execute("INSERT INTO media (source_id, external_id, canonical_url, title, creator_id) VALUES (1,'v1','https://www.pornhub.com/view_video.php?viewkey=v1','t','c1')")
    db.execute("INSERT INTO access_tokens (media_id,token_hash,token_ciphertext) VALUES (1,'hash','cipher')")
    try:
        db.execute("INSERT INTO access_tokens (media_id,token_hash,token_ciphertext) VALUES (1,'hash','cipher2')")
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("token hashes must be unique")
    db.execute("INSERT OR IGNORE INTO processed_updates (telegram_update_id) VALUES (99)")
    db.execute("INSERT OR IGNORE INTO processed_updates (telegram_update_id) VALUES (99)")
    assert db.execute("SELECT COUNT(*) FROM processed_updates WHERE telegram_update_id=99").fetchone()[0] == 1
