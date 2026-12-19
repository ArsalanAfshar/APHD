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
from processor.transports.base import StoredMessage
from processor.transports.bot_api import BOT_API_UPLOAD_LIMIT, BotApiTransport
from processor.transports.mtproto import MtprotoTransport
from processor.verification import verify_file
from processor.worker_client import WorkerClient

GIB = 1024**3


def _creator_allowlist() -> set[str]:
    return {x.strip() for x in os.environ.get("PH_AUTHORIZED_CREATOR_IDS", "").split(",") if x.strip()}


def _urls() -> list[str]:
    return [line.strip() for line in os.environ.get("PORN_URLS", "").splitlines() if line.strip()]


def _transport(size: int):
    choice = os.environ.get("UPLOAD_TRANSPORT", "auto").lower()
    if choice not in {"auto", "bot_api", "mtproto"}:
        raise ValueError("UPLOAD_TRANSPORT must be auto, bot_api, or mtproto")
    if choice == "bot_api" or (choice == "auto" and size <= BOT_API_UPLOAD_LIMIT):
        if size <= BOT_API_UPLOAD_LIMIT and os.environ.get("TELEGRAM_BOT_TOKEN"):
            return BotApiTransport()
        if choice == "bot_api":
            raise ValueError("Bot API transport requires TELEGRAM_BOT_TOKEN and files no larger than 50 MB")
    return MtprotoTransport()


def process_one(url: str, *, adapter: PornhubAdapter, max_bytes: int, allowlist: set[str], format_selector: str, metadata=None) -> dict:
    metadata = metadata or adapter.inspect(url)
    if metadata.creator_id not in allowlist:
        raise SourceRejected(f"Creator {metadata.creator_id!r} is not in PH_AUTHORIZED_CREATOR_IDS")
    client = WorkerClient()
    check = client.check(creator_id=metadata.creator_id, external_id=metadata.external_id, canonical_url=metadata.canonical_url, estimated_size=metadata.estimated_size)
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
                                        canonical_url=metadata.canonical_url, sha256=digest, estimated_size=actual_size)
            if digest_check.get("blocked"):
                client.complete_job(job_id)
                print(json.dumps({"ok": True, "skipped": True, "reason": digest_check.get("error"), "sha256": digest}))
                return digest_check
            if digest_check.get("duplicate"):
                client.complete_job(job_id)
                print(json.dumps({"ok": True, "duplicate": True, "media_id": digest_check.get("media_id"), "status": digest_check.get("status"), "sha256": digest}))
                return digest_check
            uploader = _transport(actual_size)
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
                "sha256": digest,
                "score": rank_media(metadata.raw),
                "storage_transport": stored.transport,
                "telegram_storage_chat_id": stored.chat_id,
                "telegram_storage_message_id": stored.message_id,
                "category": os.environ.get("MEDIA_CATEGORY", "general"),
                "metadata": {
                    "view_count": metadata.raw.get("view_count"),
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
    max_bytes = int(os.environ.get("MAX_MEDIA_BYTES", str(1024**3)))
    if max_bytes <= 0 or max_bytes > GIB:
        print("MAX_MEDIA_BYTES must be from 1 byte through 1 GiB on standard GitHub runners", file=sys.stderr)
        return 2
    allowlist = _creator_allowlist()
    if not allowlist:
        print("PH_AUTHORIZED_CREATOR_IDS is empty; refusing to discover or download content", file=sys.stderr)
        return 2
    urls = _urls()
    max_items = int(os.environ.get("MAX_ITEMS_PER_RUN", "10"))
    if max_items < 1 or max_items > 100:
        print("MAX_ITEMS_PER_RUN must be between 1 and 100", file=sys.stderr)
        return 2
    if len(urls) > max_items:
        print(f"PORN_URLS contains {len(urls)} items; configured per-run maximum is {max_items}", file=sys.stderr)
        return 2
    if not urls:
        print("PORN_URLS is empty; provide explicit authorized Pornhub URLs", file=sys.stderr)
        return 2
    adapter = PornhubAdapter()
    failures = 0
    for url in urls:
        try:
            metadata = adapter.inspect(url)
            if metadata.creator_id not in allowlist:
                raise SourceRejected(f"creator {metadata.creator_id!r} is not allowlisted")
            if sys.argv[1] == "discover":
                print(json.dumps({"id": metadata.external_id, "creator_id": metadata.creator_id, "title": metadata.title, "url": metadata.canonical_url, "estimated_size": metadata.estimated_size}))
            else:
                process_one(url, adapter=adapter, max_bytes=max_bytes, allowlist=allowlist,
                            format_selector=os.environ.get("YT_DLP_FORMAT", "best[ext=mp4]/best"), metadata=metadata)
        except Exception as error:
            failures += 1
            print(f"item_failed={type(error).__name__}: {error}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
