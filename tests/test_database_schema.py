from __future__ import annotations

import sqlite3
from pathlib import Path


SCHEMA = Path(__file__).parents[1] / "database" / "migrations" / "0001_initial.sql"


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
