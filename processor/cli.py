from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

load_dotenv()

from processor.downloader import download_media
from processor.ranking import rank_media
from processor.source.pornhub import PornhubAdapter, SourceRejected
from processor.source.discovery import (
    DEFAULT_DISCOVERY_URLS,
    DiscoveryConfig,
    find_popular_recent,
    find_popular_recent_from_urls,
)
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


def _discovery_config(*, batch_size: int, max_scan: int) -> DiscoveryConfig:
    return DiscoveryConfig(
        min_views=int(os.environ.get("MIN_VIEWS", "50000")),
        max_age_days=int(os.environ.get("MAX_VIDEO_AGE_DAYS", "30")),
        max_results=batch_size,
        max_scan=max_scan,
        discovery_urls=_discovery_urls(),
    )


def _metadata_payload(metadata) -> dict:
    return {
        "creator_id": metadata.creator_id,
        "external_id": metadata.external_id,
        "canonical_url": metadata.canonical_url,
        "view_count": metadata.raw.get("view_count"),
        "published_at": metadata.published_at,
        "estimated_size": metadata.estimated_size,
    }


def _format_selector() -> str:
    return "bestvideo[height<=720][height>=360]+bestaudio/best[height<=720][height>=360]"


def _valid_limits() -> tuple[int, int]:
    max_items = int(os.environ.get("MAX_ITEMS_PER_RUN", "10"))
    max_scan = int(os.environ.get("MAX_DISCOVERY_SCAN", "250"))
    if not 1 <= max_items <= 50:
        raise ValueError("MAX_ITEMS_PER_RUN must be between 1 and 50")
    if not max_items <= max_scan <= 250:
        raise ValueError("MAX_DISCOVERY_SCAN must be between MAX_ITEMS_PER_RUN and 250")
    return max_items, max_scan


def _run_local_discovery(*, submit: bool) -> int:
    allowlist = _creator_allowlist()
    if not allowlist:
        print("PH_AUTHORIZED_CREATOR_IDS must contain authorized Creator IDs", file=sys.stderr)
        return 2
    batch_size = int(os.environ.get("DISCOVERY_BATCH_SIZE", "50"))
    _, max_scan = _valid_limits()
    if not 1 <= batch_size <= 50 or batch_size > max_scan:
        print("DISCOVERY_BATCH_SIZE must be between 1 and min(50, MAX_DISCOVERY_SCAN)", file=sys.stderr)
        return 2
    config = _discovery_config(batch_size=batch_size, max_scan=max_scan)
    try:
        candidates = find_popular_recent(PornhubAdapter(), config)
    except Exception as error:
        print(f"discovery_failed={type(error).__name__}: {error}", file=sys.stderr)
        return 1
    authorized = [item for item in candidates if _creator_allowed(item.creator_id, allowlist)]
    skipped = len(candidates) - len(authorized)
    if not submit:
        for metadata in authorized:
            print(json.dumps({
                "id": metadata.external_id, "creator_id": metadata.creator_id,
                "title": metadata.title, "url": metadata.canonical_url,
                "views": metadata.raw.get("view_count"), "published_at": metadata.published_at,
                "quality": metadata.quality,
            }, ensure_ascii=False))
        print(json.dumps({"ok": True, "discovered": len(candidates), "authorized": len(authorized), "skipped_not_allowlisted": skipped}))
        return 0
    if not authorized:
        print(json.dumps({"ok": True, "discovered": len(candidates), "submitted": 0, "skipped_not_allowlisted": skipped}))
        return 0
    try:
        result = WorkerClient().submit_discovery([_metadata_payload(item) for item in authorized])
    except Exception as error:
        print(f"discovery_submit_failed={type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, "discovered": len(candidates), "skipped_not_allowlisted": skipped, **result}))
    return 0


def _run_browser_discovery(*, submit: bool) -> int:
    from processor.source.browser_discovery import discover_with_chromium

    allowlist = _creator_allowlist()
    if not allowlist:
        print("PH_AUTHORIZED_CREATOR_IDS must contain authorized Creator IDs", file=sys.stderr)
        return 2
    batch_size = int(os.environ.get("DISCOVERY_BATCH_SIZE", "50"))
    _, max_scan = _valid_limits()
    if not 1 <= batch_size <= 50 or batch_size > max_scan:
        print("DISCOVERY_BATCH_SIZE must be between 1 and min(50, MAX_DISCOVERY_SCAN)", file=sys.stderr)
        return 2

    config = _discovery_config(batch_size=batch_size, max_scan=max_scan)
    cookie_file = None
    old_cookie_file = os.environ.get("PORN_COOKIES_FILE")
    try:
        urls, cookie_file = discover_with_chromium(
            config,
            age_wait_seconds=int(os.environ.get("CHROME_AGE_WAIT_SECONDS", "180")),
        )
        os.environ["PORN_COOKIES_FILE"] = str(cookie_file)
        candidates = find_popular_recent_from_urls(
            PornhubAdapter(), urls, config,
            progress=lambda done, total: print(f"Checked {done}/{total} video URLs", flush=True),
        )
    except Exception as error:
        print(f"browser_discovery_failed={type(error).__name__}: {error}", file=sys.stderr)
        return 1
    finally:
        if old_cookie_file is None:
            os.environ.pop("PORN_COOKIES_FILE", None)
        else:
            os.environ["PORN_COOKIES_FILE"] = old_cookie_file
        if cookie_file:
            cookie_file.unlink(missing_ok=True)

    authorized = [item for item in candidates if _creator_allowed(item.creator_id, allowlist)]
    skipped = len(candidates) - len(authorized)
    for metadata in authorized:
        print(json.dumps({
            "id": metadata.external_id,
            "creator_id": metadata.creator_id,
            "url": metadata.canonical_url,
            "views": metadata.raw.get("view_count"),
            "published_at": metadata.published_at,
        }, ensure_ascii=False))

    if not submit:
        print(json.dumps({
            "ok": True,
            "browser_urls": len(urls),
            "eligible": len(candidates),
            "authorized": len(authorized),
            "skipped_not_allowlisted": skipped,
        }))
        return 0
    if not authorized:
        print(json.dumps({
            "ok": True,
            "browser_urls": len(urls),
            "eligible": len(candidates),
            "submitted": 0,
            "skipped_not_allowlisted": skipped,
        }))
        return 0
    try:
        result = WorkerClient().submit_discovery([_metadata_payload(item) for item in authorized])
    except Exception as error:
        print(f"discovery_submit_failed={type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(json.dumps({
        "ok": True,
        "browser_urls": len(urls),
        "eligible": len(candidates),
        "skipped_not_allowlisted": skipped,
        **result,
    }))
    return 0


def _run_queued_processing() -> int:
    allowlist = _creator_allowlist()
    if not allowlist:
        print("PH_AUTHORIZED_CREATOR_IDS must contain authorized Creator IDs", file=sys.stderr)
        return 2
    max_items, _ = _valid_limits()
    max_bytes = int(os.environ.get("MAX_MEDIA_BYTES", str(GIB)))
    if max_bytes <= 0 or max_bytes > GIB:
        print("MAX_MEDIA_BYTES must be from 1 byte through 1 GiB on standard GitHub runners", file=sys.stderr)
        return 2
    client = WorkerClient()
    adapter = PornhubAdapter()
    attempted = failures = skipped = 0
    for _ in range(max_items):
        try:
            candidate = client.claim_candidate()
        except Exception as error:
            print(f"candidate_claim_failed={type(error).__name__}: {error}", file=sys.stderr)
            return 1
        if candidate is None:
            break
        candidate_id = int(candidate["id"])
        attempted += 1
        try:
            creator_id = str(candidate["creator_id"])
            if not _creator_allowed(creator_id, allowlist):
                client.complete_candidate(candidate_id)
                skipped += 1
                print(f"candidate_skipped={candidate_id}:creator_not_allowlisted", file=sys.stderr)
                continue
            metadata = adapter.inspect(str(candidate["canonical_url"]))
            if metadata.creator_id != creator_id or metadata.external_id != str(candidate["external_id"]):
                raise SourceRejected("Candidate URL resolved to a different creator or media id")
            result = process_one(
                metadata.canonical_url, adapter=adapter, max_bytes=max_bytes,
                allowlist=allowlist, format_selector=_format_selector(), metadata=metadata,
            )
            if result.get("skipped") or result.get("duplicate"):
                skipped += 1
            client.complete_candidate(candidate_id)
        except Exception as error:
            failures += 1
            print(f"candidate_failed={candidate_id}:{type(error).__name__}: {error}", file=sys.stderr)
            try:
                client.fail_candidate(candidate_id, f"{type(error).__name__}: {error}")
            except Exception as state_error:
                print(f"candidate_state_update_warning={type(state_error).__name__}", file=sys.stderr)
    print(json.dumps({"ok": failures == 0, "attempted": attempted, "skipped": skipped, "failed": failures}))
    return 1 if failures else 0


def main() -> int:
    commands = {"discover", "submit-discovery", "discover-browser", "submit-browser-discovery", "run"}
    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        print(
            "usage: python -m processor.cli "
            "{discover|submit-discovery|discover-browser|submit-browser-discovery|run}",
            file=sys.stderr,
        )
        return 2
    mode = sys.argv[1]
    if mode == "run":
        return _run_queued_processing()
    if mode in {"discover-browser", "submit-browser-discovery"}:
        return _run_browser_discovery(submit=mode == "submit-browser-discovery")
    return _run_local_discovery(submit=mode == "submit-discovery")


if __name__ == "__main__":
    raise SystemExit(main())
