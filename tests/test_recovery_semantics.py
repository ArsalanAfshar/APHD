from __future__ import annotations

import sqlite3
from pathlib import Path


SCHEMA = Path(__file__).parents[1] / "database" / "migrations" / "0001_initial.sql"


def seeded_db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA.read_text(encoding="utf-8"))
    db.execute("INSERT INTO users (telegram_user_id) VALUES (123)")
    db.execute("INSERT INTO sources (adapter_key, creator_id, display_name, authorization_basis, redistribution_confirmed) VALUES ('pornhub','c1','c1','authorized redistribution record',1)")
    db.execute("INSERT INTO media (source_id, external_id, canonical_url, title, creator_id, status) VALUES (1,'v1','https://www.pornhub.com/view_video.php?viewkey=v1','t','c1','published')")
    db.execute("INSERT INTO access_tokens (media_id,token_hash,token_ciphertext) VALUES (1,'hash','cipher')")
    db.execute("INSERT INTO delivery_requests (idempotency_key,telegram_update_id,user_telegram_id,media_id,access_token_id,status) VALUES ('update:1',1,123,1,1,'sent')")
    db.execute("INSERT INTO deletion_tasks (delivery_request_id,idempotency_key,chat_id,message_id,run_at,next_attempt_at,status) VALUES (1,'delete:1',123,90,datetime('now'),datetime('now'),'scheduled')")
    return db


def test_duplicate_queue_delivery_only_one_worker_claims_task():
    db = seeded_db()
    claimed_a = db.execute("UPDATE deletion_tasks SET status='leased', lease_until=datetime('now','+60 seconds') WHERE id=1 AND status='scheduled'").rowcount
    claimed_b = db.execute("UPDATE deletion_tasks SET status='leased', lease_until=datetime('now','+60 seconds') WHERE id=1 AND status='scheduled'").rowcount
    assert (claimed_a, claimed_b) == (1, 0)


def test_worker_interruption_expired_lease_is_recovered():
    db = seeded_db()
    db.execute("UPDATE deletion_tasks SET status='leased', lease_until=datetime('now','-1 second') WHERE id=1")
    recovered = db.execute("UPDATE deletion_tasks SET status='scheduled', lease_until=NULL WHERE status='leased' AND lease_until<CURRENT_TIMESTAMP").rowcount
    assert recovered == 1
    assert db.execute("SELECT status FROM deletion_tasks WHERE id=1").fetchone()[0] == 'scheduled'


def test_telegram_429_backoff_is_persisted_and_sweepable():
    db = seeded_db()
    db.execute("UPDATE deletion_tasks SET status='leased', attempts=1, lease_until=datetime('now','+60 seconds') WHERE id=1")
    db.execute("UPDATE deletion_tasks SET status='scheduled', lease_until=NULL, next_attempt_at=datetime('now','+17 seconds'), last_error='429 retry_after=17' WHERE id=1")
    row = db.execute("SELECT status, next_attempt_at FROM deletion_tasks WHERE id=1").fetchone()
    assert row['status'] == 'scheduled'
    assert row['next_attempt_at'] > db.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]
    db.execute("UPDATE deletion_tasks SET next_attempt_at=datetime('now','-1 second') WHERE id=1")
    assert db.execute("SELECT COUNT(*) FROM deletion_tasks WHERE status='scheduled' AND next_attempt_at<=CURRENT_TIMESTAMP").fetchone()[0] == 1


def test_repeated_delete_after_success_is_noop_and_duplicate_delivery_key_is_rejected():
    db = seeded_db()
    db.execute("UPDATE deletion_tasks SET status='deleted' WHERE id=1 AND status='scheduled'")
    retry_claim = db.execute("UPDATE deletion_tasks SET status='leased' WHERE id=1 AND status='scheduled'").rowcount
    assert retry_claim == 0
    try:
        db.execute("INSERT INTO delivery_requests (idempotency_key,telegram_update_id,user_telegram_id,media_id,access_token_id) VALUES ('update:1',1,123,1,1)")
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError('duplicate Telegram update/request must be rejected')


def test_ambiguous_interrupted_delivery_is_not_resent():
    db = seeded_db()
    db.execute("UPDATE delivery_requests SET status='sending', send_lease_until=datetime('now','-1 second') WHERE id=1")
    db.execute("UPDATE delivery_requests SET status='uncertain', send_lease_until=NULL WHERE status='sending' AND send_lease_until<CURRENT_TIMESTAMP")
    assert db.execute("SELECT status FROM delivery_requests WHERE id=1").fetchone()[0] == 'uncertain'
    assert db.execute("UPDATE delivery_requests SET status='sending' WHERE id=1 AND status='pending'").rowcount == 0


def test_processing_job_is_idempotent_and_expired_lease_can_be_reclaimed():
    db = seeded_db()
    db.execute("INSERT INTO jobs (kind,idempotency_key,status) VALUES ('process','process:v1','queued')")
    first = db.execute("UPDATE jobs SET status='running', attempts=attempts+1, lease_until=datetime('now','+6 hours') WHERE id=1 AND status='queued'").rowcount
    duplicate = db.execute("UPDATE jobs SET status='running', attempts=attempts+1 WHERE id=1 AND (status='queued' OR (status='running' AND lease_until<CURRENT_TIMESTAMP))").rowcount
    assert (first, duplicate) == (1, 0)
    db.execute("UPDATE jobs SET lease_until=datetime('now','-1 second') WHERE id=1")
    recovered = db.execute("UPDATE jobs SET status='running', attempts=attempts+1, lease_until=datetime('now','+6 hours') WHERE id=1 AND (status='queued' OR (status='running' AND lease_until<CURRENT_TIMESTAMP))").rowcount
    assert recovered == 1
    assert db.execute("SELECT attempts FROM jobs WHERE id=1").fetchone()[0] == 2
