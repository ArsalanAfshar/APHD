from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from processor.downloader import download_media
from processor.ranking import rank_media
from processor.source.pornhub import PornhubAdapter, SourceRejected
from processor.source.discovery import DEFAULT_DISCOVERY_URLS, DiscoveryConfig, find_popular_recent
from processor.transports.base import StoredMessage
from processor.transports.mtproto import MtprotoTransport
from processor.verification import verify_file
from processor.worker_client import WorkerClient

GIB = 1024**3


def _creator_allowlist() -> set[str]:
    return {x.strip() for x in os.environ.get("PH_AUTHORIZED_CREATOR_IDS", "").split(",") if x.strip()}


def _creator_allowed(creator_id: str, allowlist: set[str]) -> bool:
    return "*" in allowlist or creator_id in allowlist


def _discovery_urls() -> tuple[str, ...]:
    raw = os.environ.get("PORN_DISCOVERY_URLS", "")
    if not raw.strip():
        return DEFAULT_DISCOVERY_URLS
    return tuple(item.strip() for line in raw.splitlines() for item in line.split(",") if item.strip())


def _transport():
    choice = os.environ.get("UPLOAD_TRANSPORT", "mtproto").lower()
    if choice != "mtproto":
        raise ValueError("UPLOAD_TRANSPORT must be mtproto; Bot API uploads are disabled")
    return MtprotoTransport()


def process_one(url: str, *, adapter: PornhubAdapter, max_bytes: int, allowlist: set[str], format_selector: str, metadata=None) -> dict:
    metadata = metadata or adapter.inspect(url)
    if not _creator_allowed(metadata.creator_id, allowlist):
        raise SourceRejected(f"Creator {metadata.creator_id!r} is not in PH_AUTHORIZED_CREATOR_IDS")
    client = WorkerClient()
    check = client.check(creator_id=metadata.creator_id, external_id=metadata.external_id, canonical_url=metadata.canonical_url, estimated_size=metadata.estimated_size,
                         view_count=metadata.raw.get("view_count"), published_at=metadata.published_at)
    if check.get("blocked"):
        print(json.dumps({"ok": True, "skipped": True, "reason": check.get("error")}))
        return check
    if check.get("duplicate"):
        print(json.dumps({"ok": True, "duplicate": True, "media_id": check.get("media_id"), "status": check.get("status")}))
        return check
    claim = client.claim_job(creator_id=metadata.creator_id, external_id=metadata.external_id, canonical_url=metadata.canonical_url)
    if claim.get("duplicate"):
        return claim
    if not claim.get("claimed"):
        print(json.dumps({"ok": True, "skipped": True, "job_status": claim.get("status", "busy")}))
        return claim
    job_id = int(claim["job_id"])
    stored: StoredMessage | None = None
    ingest_attempted = False
    uploader = None
    try:
        if metadata.estimated_size and metadata.estimated_size > max_bytes:
            raise ValueError(f"Advertised size {metadata.estimated_size} exceeds configured cap {max_bytes}")
        storage_channel = int(os.environ["STORAGE_CHANNEL_ID"])
        with tempfile.TemporaryDirectory(prefix="aphd-media-") as temp:
            directory = Path(temp)
            file_path = download_media(metadata, directory, max_bytes=max_bytes, quality_format=format_selector)
            actual_size, digest = verify_file(file_path, max_bytes=max_bytes, expected_bytes=metadata.estimated_size)
            digest_check = client.check(creator_id=metadata.creator_id, external_id=metadata.external_id,
                                        canonical_url=metadata.canonical_url, sha256=digest, estimated_size=actual_size,
                                        view_count=metadata.raw.get("view_count"), published_at=metadata.published_at)
            if digest_check.get("blocked"):
                client.complete_job(job_id)
                print(json.dumps({"ok": True, "skipped": True, "reason": digest_check.get("error"), "sha256": digest}))
                return digest_check
            if digest_check.get("duplicate"):
                client.complete_job(job_id)
                print(json.dumps({"ok": True, "duplicate": True, "media_id": digest_check.get("media_id"), "status": digest_check.get("status"), "sha256": digest}))
                return digest_check
            uploader = _transport()
            stored = uploader.upload(file_path, chat_id=storage_channel, caption=metadata.title)
            if stored.chat_id != storage_channel or stored.reported_size not in (None, actual_size):
                raise RuntimeError("Uploaded Telegram message does not match requested storage channel/size")
            payload = {
                "creator_id": metadata.creator_id,
                "external_id": metadata.external_id,
                "canonical_url": metadata.canonical_url,
                "title": metadata.title,
                "description": metadata.description,
                "published_at": metadata.published_at,
                "duration_seconds": metadata.duration_seconds,
                "quality": metadata.quality,
                "thumbnail_url": metadata.raw.get("thumbnail"),
                "mime_type": metadata.mime_type,
                "byte_size": actual_size,
                "view_count": int(metadata.raw.get("view_count") or 0),
                "sha256": digest,
                "score": rank_media(metadata.raw),
                "storage_transport": stored.transport,
                "telegram_storage_chat_id": stored.chat_id,
                "telegram_storage_message_id": stored.message_id,
                "category": os.environ.get("MEDIA_CATEGORY", "general"),
                "metadata": {
                    "view_count": metadata.raw.get("view_count"),
                    "categories": metadata.raw.get("categories") or [],
                    "tags": metadata.raw.get("tags") or [],
                    "extractor": metadata.raw.get("extractor_key"),
                    "source_host": urlparse(metadata.canonical_url).hostname,
                },
            }
            # Once an ingest request is sent, a timeout is ambiguous: the Worker may have committed it.
            # Retain the private archive message on ambiguity rather than break a committed D1 reference.
            ingest_attempted = True
            result = client.ingest(payload)
            if result.get("duplicate") and uploader is not None:
                uploader.delete(stored)
                stored = None
            print(json.dumps({"ok": True, "media_id": result.get("media_id"), "duplicate": result.get("duplicate", False), "size": actual_size, "sha256": digest}))
            return result
    except Exception as error:
        if stored is not None and uploader is not None and not ingest_attempted:
            try:
                uploader.delete(stored)
            except Exception as cleanup_error:
                print(f"storage_cleanup_warning={type(cleanup_error).__name__}", file=sys.stderr)
        elif stored is not None and ingest_attempted:
            print(f"storage_retained_for_reconciliation=message:{stored.message_id}", file=sys.stderr)
        try:
            client.fail_job(job_id, type(error).__name__)
        except Exception as state_error:
            print(f"job_state_update_warning={type(state_error).__name__}; lease recovery will apply", file=sys.stderr)
        raise


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in {"run", "discover"}:
        print("usage: python -m processor.cli {discover|run}", file=sys.stderr)
        return 2
    mode = sys.argv[1]
    max_bytes = int(os.environ.get("MAX_MEDIA_BYTES", str(GIB)))
    if max_bytes <= 0 or max_bytes > GIB:
        print("MAX_MEDIA_BYTES must be from 1 byte through 1 GiB on standard GitHub runners", file=sys.stderr)
        return 2
    allowlist = _creator_allowlist()
    if mode == "run" and not allowlist:
        print("PH_AUTHORIZED_CREATOR_IDS must be '*' for a declared blanket scope or list authorized Creator IDs", file=sys.stderr)
        return 2
    max_items = int(os.environ.get("MAX_ITEMS_PER_RUN", "15"))
    max_scan = int(os.environ.get("MAX_DISCOVERY_SCAN", "100"))
    if not 1 <= max_items <= 15 or not max_items <= max_scan <= 250:
        print("MAX_ITEMS_PER_RUN must be 1..15 and MAX_DISCOVERY_SCAN must be between it and 250", file=sys.stderr)
        return 2
    configured_age = int(os.environ.get("MAX_VIDEO_AGE_DAYS", "30"))
    configured_views = int(os.environ.get("MIN_VIEWS", "50000"))
    config = DiscoveryConfig(
        min_views=configured_views,
        max_age_days=configured_age,
        max_results=max_items,
        max_scan=max_scan,
        discovery_urls=_discovery_urls(),
    )
    adapter = PornhubAdapter()
    try:
        candidates = find_popular_recent(adapter, config)
    except Exception as error:
        print(f"discovery_failed={type(error).__name__}: {error}", file=sys.stderr)
        return 1
    if mode == "discover":
        for metadata in candidates:
            print(json.dumps({
                "id": metadata.external_id, "creator_id": metadata.creator_id,
                "title": metadata.title, "url": metadata.canonical_url,
                "views": metadata.raw.get("view_count"), "published_at": metadata.published_at,
                "quality": metadata.quality,
            }, ensure_ascii=False))
        if not candidates:
            print(json.dumps({"ok": True, "selected": 0, "reason": "no_candidates_met_filters"}))
        return 0
    client = WorkerClient()
    selected = []
    for metadata in candidates:
        if not _creator_allowed(metadata.creator_id, allowlist):
            print(f"candidate_skipped={metadata.external_id}:creator_not_allowlisted", file=sys.stderr)
            continue
        try:
            check = client.check(
                creator_id=metadata.creator_id, external_id=metadata.external_id,
                canonical_url=metadata.canonical_url, estimated_size=metadata.estimated_size,
                view_count=metadata.raw.get("view_count"), published_at=metadata.published_at,
            )
        except Exception as error:
            print(f"candidate_check_failed={metadata.external_id}:{type(error).__name__}", file=sys.stderr)
            continue
        if check.get("blocked"):
            print(f"candidate_skipped={metadata.external_id}:{check.get('error', 'blocked')}", file=sys.stderr)
            continue
        if check.get("duplicate"):
            continue
        selected.append(metadata)
        if len(selected) >= max_items:
            break
    if not selected:
        print(json.dumps({"ok": True, "selected": 0, "reason": "no_new_candidates_meeting_filters_and_authorization"}))
        return 0
    format_selector = "bestvideo[height<=720][height>=360]+bestaudio/best[height<=720][height>=360]"
    failures = 0
    for metadata in selected:
        try:
            process_one(
                metadata.canonical_url, adapter=adapter, max_bytes=max_bytes,
                allowlist=allowlist, format_selector=format_selector, metadata=metadata,
            )
        except Exception as error:
            failures += 1
            print(f"item_failed={metadata.external_id}:{type(error).__name__}: {error}", file=sys.stderr)
    print(json.dumps({"ok": failures == 0, "selected": len(selected), "failed": failures}))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
