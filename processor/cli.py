from __future__ import annotations

import base64
import json
import os
import sys
from datetime import date, datetime, timezone
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

load_dotenv()

from processor.downloader import (
    DEFAULT_MAX_MEDIA_BYTES,
    MAX_SOURCE_MEDIA_BYTES,
    create_midpoint_thumbnail,
    create_source_thumbnail,
    download_media,
    probe_video,
)
from processor.ranking import rank_media
from processor.source.pornhub import PornhubAdapter, SourceRejected
from processor.source.discovery import (
    DEFAULT_DISCOVERY_URLS,
    DiscoveryConfig,
    MAX_AGE_DAYS_DEFAULT,
    MAX_HEIGHT,
    MIN_HEIGHT,
    MIN_VIEWS_DEFAULT,
    MAX_SCAN_DEFAULT,
    MAX_SCAN_HARD_LIMIT,
    find_popular_recent,
)
from processor.transports.base import StoredMessage
from processor.transports.mtproto import MtprotoTransport
from processor.verification import verify_file
from processor.worker_client import WorkerClient

TELEGRAM_UPLOAD_LOCK = threading.Lock()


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


def process_one(
    url: str, *, adapter: PornhubAdapter, max_bytes: int, allowlist: set[str], format_selector: str,
    metadata=None, source_max_bytes: int = MAX_SOURCE_MEDIA_BYTES, max_parallel_media: int = 1,
) -> dict:
    metadata = metadata or adapter.inspect(url)
    if not _creator_allowed(metadata.creator_id, allowlist):
        raise SourceRejected(f"Creator {metadata.creator_id!r} is not in PH_AUTHORIZED_CREATOR_IDS")
    client = WorkerClient()
    initial_estimate = metadata.estimated_size if metadata.estimated_size and metadata.estimated_size <= max_bytes else None
    check = client.check(creator_id=metadata.creator_id, external_id=metadata.external_id, canonical_url=metadata.canonical_url, estimated_size=initial_estimate,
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
        storage_channel = int(os.environ["STORAGE_CHANNEL_ID"])
        with tempfile.TemporaryDirectory(prefix="aphd-media-") as temp:
            directory = Path(temp)
            file_path = download_media(
                metadata, directory, max_bytes=max_bytes, quality_format=format_selector,
                source_max_bytes=source_max_bytes, resource_multiplier=max_parallel_media,
            )
            video_info = probe_video(file_path)
            print(f"stage=download_verified file_bytes={file_path.stat().st_size} quality={video_info.quality}", flush=True)
            actual_size, digest = verify_file(file_path, max_bytes=max_bytes)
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
            print(f"stage=archive_upload_start transport=mtproto file_bytes={actual_size}", flush=True)
            print("stage=archive_upload_waiting_for_slot", flush=True)
            with TELEGRAM_UPLOAD_LOCK:
                stored = uploader.upload(
                    file_path, chat_id=storage_channel, caption=metadata.title,
                    duration_seconds=video_info.duration_seconds, width=video_info.width, height=video_info.height,
                )
            print(f"stage=archive_upload_complete message_id={stored.message_id} file_bytes={stored.reported_size}", flush=True)
            if stored.chat_id != storage_channel or stored.reported_size not in (None, actual_size):
                raise RuntimeError("Uploaded Telegram message does not match requested storage channel/size")
            # Prefer the source's original thumbnail, but download and cache it locally rather
            # than making Telegram fetch a signed CDN URL. Fall back to a video frame if needed.
            thumbnail_url = None
            payload = {
                "creator_id": metadata.creator_id,
                "external_id": metadata.external_id,
                "canonical_url": metadata.canonical_url,
                "title": metadata.title,
                "description": metadata.description,
                "published_at": metadata.published_at,
                "duration_seconds": video_info.duration_seconds,
                "quality": video_info.quality,
                "thumbnail_url": thumbnail_url,
                "mime_type": video_info.mime_type,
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
            thumbnail_path = None
            source_thumbnail = metadata.raw.get("thumbnail")
            if isinstance(source_thumbnail, str) and source_thumbnail.strip():
                try:
                    thumbnail_path = create_source_thumbnail(
                        source_thumbnail, directory / "source-thumbnail.jpg",
                    )
                except Exception as error:
                    print(f"source_thumbnail_unavailable={type(error).__name__}; using midpoint frame", file=sys.stderr)
            if thumbnail_path is None:
                thumbnail_path = create_midpoint_thumbnail(
                    file_path, directory / "midpoint-thumbnail.jpg",
                    duration_seconds=video_info.duration_seconds,
                )
            payload["thumbnail_image_b64"] = base64.b64encode(thumbnail_path.read_bytes()).decode("ascii")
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


def _format_selector() -> str:
    return (
        "bestvideo[height<=720][height>480]+bestaudio/best[height<=720][height>480]/"
        "bestvideo[height<=480][height>360]+bestaudio/best[height<=480][height>360]/"
        "bestvideo[height<=360][height>=360]+bestaudio/best[height<=360][height>=360]/"
        "bestvideo[height>=360]+bestaudio/best[height>=360]"
    )


def _queued_candidate_skip_reason(metadata) -> str | None:
    info = metadata.raw
    availability = str(info.get("availability") or "public").lower()
    if availability not in {"public", "free"} or any(
        info.get(flag) is True for flag in ("is_private", "is_paid", "requires_subscription", "is_locked")
    ):
        return "not_public_free"
    views = info.get("view_count")
    if type(views) is not int or views < MIN_VIEWS_DEFAULT:
        return "below_minimum_views"
    raw_date = metadata.published_at
    try:
        published = (
            datetime.strptime(raw_date, "%Y%m%d").date()
            if raw_date and len(raw_date) == 8 and raw_date.isdigit()
            else date.fromisoformat(raw_date[:10]) if raw_date else None
        )
    except ValueError:
        published = None
    if published is None:
        return "missing_publish_date"
    age_days = (datetime.now(timezone.utc).date() - published).days
    if age_days < 0 or age_days > MAX_AGE_DAYS_DEFAULT:
        return "outside_recency_window"
    available_heights = [
        int(item["height"]) for item in (info.get("formats") or [])
        if isinstance(item, dict) and isinstance(item.get("height"), (int, float))
    ]
    has_supported_quality = any(MIN_HEIGHT <= height <= MAX_HEIGHT for height in available_heights)
    has_transcodable_source = any(height > MAX_HEIGHT for height in available_heights)
    if not has_supported_quality and not has_transcodable_source:
        return "no_supported_quality"
    return None


def _valid_limits() -> tuple[int, int]:
    max_items = int(os.environ.get("MAX_ITEMS_PER_RUN", "10"))
    max_scan = int(os.environ.get("MAX_DISCOVERY_SCAN", str(MAX_SCAN_DEFAULT)))
    if not 1 <= max_items <= 20:
        raise ValueError("MAX_ITEMS_PER_RUN must be between 1 and 20")
    if not max_items <= max_scan <= MAX_SCAN_HARD_LIMIT:
        raise ValueError(f"MAX_DISCOVERY_SCAN must be between MAX_ITEMS_PER_RUN and {MAX_SCAN_HARD_LIMIT}")
    return max_items, max_scan


def _run_local_discovery(*, submit: bool) -> int:
    allowlist = _creator_allowlist()
    if not allowlist:
        print("PH_AUTHORIZED_CREATOR_IDS must contain authorized Creator IDs", file=sys.stderr)
        return 2
    batch_size = int(os.environ.get("DISCOVERY_BATCH_SIZE", "200"))
    _, max_scan = _valid_limits()
    if not 1 <= batch_size <= 200 or batch_size > max_scan:
        print("DISCOVERY_BATCH_SIZE must be between 1 and min(200, MAX_DISCOVERY_SCAN)", file=sys.stderr)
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
        result = WorkerClient().submit_discovery_urls([item.canonical_url for item in authorized])
    except Exception as error:
        print(f"discovery_submit_failed={type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, "discovered": len(candidates), "skipped_not_allowlisted": skipped, **result}))
    return 0


def _process_claimed_candidate(
    candidate: dict, *, url_candidate: bool, client: WorkerClient, max_bytes: int,
    allowlist: set[str], source_max_bytes: int, max_parallel_media: int,
) -> str:
    candidate_id = int(candidate["id"])
    try:
        adapter = PornhubAdapter()
        if url_candidate:
            metadata = adapter.inspect(str(candidate["canonical_url"]))
            if not _creator_allowed(metadata.creator_id, allowlist):
                client.complete_discovery_url(candidate_id, outcome="rejected", reason="creator_not_allowlisted")
                return "rejected"
            skip_reason = _queued_candidate_skip_reason(metadata)
            if skip_reason:
                client.complete_discovery_url(candidate_id, outcome="rejected", reason=skip_reason)
                print(f"candidate_skipped={candidate_id}:{skip_reason}", file=sys.stderr)
                return "rejected"
        else:
            creator_id = str(candidate["creator_id"])
            if not _creator_allowed(creator_id, allowlist):
                client.complete_candidate(candidate_id)
                print(f"candidate_skipped={candidate_id}:creator_not_allowlisted", file=sys.stderr)
                return "rejected"
            metadata = adapter.inspect(str(candidate["canonical_url"]))
            if metadata.creator_id != creator_id or metadata.external_id != str(candidate["external_id"]):
                raise SourceRejected("Candidate URL resolved to a different creator or media id")

        result = process_one(
            metadata.canonical_url, adapter=adapter, max_bytes=max_bytes,
            allowlist=allowlist, format_selector=_format_selector(), metadata=metadata,
            source_max_bytes=source_max_bytes, max_parallel_media=max_parallel_media,
        )
        if result.get("duplicate"):
            outcome = "duplicate"
        elif result.get("skipped") or result.get("blocked"):
            outcome = "rejected"
        else:
            outcome = "qualified"
        if url_candidate:
            client.complete_discovery_url(candidate_id, outcome=outcome, reason=result.get("error"))
        else:
            client.complete_candidate(candidate_id)
        return outcome
    except Exception as error:
        print(f"candidate_failed={candidate_id}:{type(error).__name__}: {error}", file=sys.stderr)
        try:
            if url_candidate:
                client.fail_discovery_url(candidate_id, f"{type(error).__name__}: {error}")
            else:
                client.fail_candidate(candidate_id, f"{type(error).__name__}: {error}")
        except Exception as state_error:
            print(f"candidate_state_update_warning={type(state_error).__name__}", file=sys.stderr)
        return "failed"


def _repair_failed_thumbnail_media(
    client: WorkerClient, *, deadline: float | None = None,
) -> tuple[int, int, int]:
    try:
        repairs = client.list_thumbnail_repairs(limit=50)
    except Exception as error:
        print(f"thumbnail_repair_list_failed={type(error).__name__}: {error}", file=sys.stderr)
        return 0, 1, 0
    if not repairs:
        return 0, 0, 0

    transport = MtprotoTransport()
    repaired = failed = deferred = 0
    for index, item in enumerate(repairs):
        if deadline is not None and time.monotonic() >= deadline:
            deferred = len(repairs) - index
            print(f"thumbnail_repair_deferred={deferred}:action_time_budget", flush=True)
            break
        media_id = int(item["media_id"])
        try:
            with tempfile.TemporaryDirectory(prefix=f"aphd-thumbnail-repair-{media_id}-") as temp:
                directory = Path(temp)
                source = transport.download_stored_video(
                    int(item["telegram_storage_chat_id"]),
                    int(item["telegram_storage_message_id"]),
                    directory / f"{media_id}.archive.mp4",
                )
                info = probe_video(source)
                thumbnail = None
                source_thumbnail = item.get("source_thumbnail_url")
                if isinstance(source_thumbnail, str) and source_thumbnail:
                    try:
                        thumbnail = create_source_thumbnail(
                            source_thumbnail, directory / "source-thumbnail.jpg",
                        )
                    except Exception as error:
                        print(f"repair_source_thumbnail_unavailable media_id={media_id}: {type(error).__name__}; using midpoint", file=sys.stderr)
                if thumbnail is None:
                    thumbnail = create_midpoint_thumbnail(
                        source, directory / "midpoint-thumbnail.jpg",
                        duration_seconds=info.duration_seconds,
                    )
                encoded = base64.b64encode(thumbnail.read_bytes()).decode("ascii")
                client.repair_media_thumbnail(media_id, encoded)
            repaired += 1
            print(f"stage=thumbnail_repaired media_id={media_id}", flush=True)
        except Exception as error:
            failed += 1
            print(f"thumbnail_repair_failed media_id={media_id}: {type(error).__name__}: {error}", file=sys.stderr)
    return repaired, failed, deferred


def _run_thumbnail_repairs() -> int:
    client = WorkerClient()
    run_timeout = max(60, int(os.environ.get("PROCESSOR_RUN_TIMEOUT_SECONDS", "20700")))
    try:
        started_at = float(os.environ.get("PROCESSOR_RUN_STARTED_AT", str(time.time())))
    except ValueError:
        started_at = time.time()
    remaining_budget = max(0, run_timeout - max(0, time.time() - started_at))
    deadline = time.monotonic() + remaining_budget
    repaired, failed, deferred = _repair_failed_thumbnail_media(client, deadline=deadline)
    print(json.dumps({
        "ok": failed == 0 and deferred == 0,
        "thumbnail_repaired": repaired,
        "thumbnail_failed": failed,
        "thumbnail_deferred": deferred,
    }))
    return 0 if failed == 0 and deferred == 0 else 1


def _run_queued_processing() -> int:
    allowlist = _creator_allowlist()
    if not allowlist:
        print("PH_AUTHORIZED_CREATOR_IDS must contain authorized Creator IDs", file=sys.stderr)
        return 2
    max_items, _ = _valid_limits()
    try:
        target_count = int(os.environ.get("TARGET_VIDEO_COUNT", str(max_items)))
    except ValueError:
        print("TARGET_VIDEO_COUNT must be an integer between 1 and 100", file=sys.stderr)
        return 2
    if not 1 <= target_count <= 100:
        print("TARGET_VIDEO_COUNT must be between 1 and 100", file=sys.stderr)
        return 2
    try:
        parallelism = int(os.environ.get("MAX_PARALLEL_MEDIA", "2"))
    except ValueError:
        parallelism = 0
    if parallelism not in (1, 2):
        print("MAX_PARALLEL_MEDIA must be 1 or 2 on the standard GitHub runner", file=sys.stderr)
        return 2
    wait_for_target = os.environ.get("WAIT_FOR_TARGET", "false").lower() in {"1", "true", "yes", "on"}
    configured_max_bytes = int(os.environ.get("MAX_MEDIA_BYTES", str(DEFAULT_MAX_MEDIA_BYTES)))
    if configured_max_bytes <= 0:
        print("MAX_MEDIA_BYTES must be positive", file=sys.stderr)
        return 2
    max_bytes = min(configured_max_bytes, DEFAULT_MAX_MEDIA_BYTES)
    if configured_max_bytes > max_bytes:
        print(f"MAX_MEDIA_BYTES clamped to the hard cap of {max_bytes} bytes", file=sys.stderr)
    source_max_bytes = int(os.environ.get("MAX_SOURCE_MEDIA_BYTES", str(MAX_SOURCE_MEDIA_BYTES)))
    if not 0 < source_max_bytes <= MAX_SOURCE_MEDIA_BYTES:
        print(f"MAX_SOURCE_MEDIA_BYTES must be between 1 and {MAX_SOURCE_MEDIA_BYTES}", file=sys.stderr)
        return 2
    client = WorkerClient()
    attempted = failed = skipped = qualified = 0
    run_timeout = max(60, int(os.environ.get("PROCESSOR_RUN_TIMEOUT_SECONDS", "20700")))
    try:
        started_at = float(os.environ.get("PROCESSOR_RUN_STARTED_AT", str(time.time())))
    except ValueError:
        started_at = time.time()
    remaining_budget = max(0, run_timeout - max(0, time.time() - started_at))
    deadline = time.monotonic() + remaining_budget
    print(f"processor_plan target={target_count} parallel={parallelism} ffmpeg_threads_per_video=2 run_timeout_seconds={run_timeout}", flush=True)
    queue_exhausted = False
    with ThreadPoolExecutor(max_workers=parallelism, thread_name_prefix="aphd-media") as pool:
        while time.monotonic() < deadline:
            slots = min(parallelism, max(1, target_count - qualified))
            claimed: list[tuple[dict, bool]] = []
            for _ in range(slots):
                try:
                    url_candidate = client.claim_discovery_url()
                    legacy_candidate = None if url_candidate else client.claim_candidate()
                except Exception as error:
                    print(f"candidate_claim_failed={type(error).__name__}: {error}", file=sys.stderr)
                    return 1
                candidate = url_candidate or legacy_candidate
                if candidate is None:
                    break
                claimed.append((candidate, url_candidate is not None))
            if not claimed:
                retry_after = max(
                    client.last_discovery_url_retry_after_seconds,
                    client.last_discovery_candidate_retry_after_seconds,
                )
                remaining = deadline - time.monotonic()
                if retry_after > 0 and remaining > 1:
                    pause = min(retry_after, int(remaining))
                    print(f"stage=queue_wait retry_after_seconds={pause} qualified={qualified}/{target_count}", flush=True)
                    time.sleep(pause)
                    continue
                queue_exhausted = retry_after == 0
                print(f"stage=queue_empty qualified={qualified}/{target_count} attempted={attempted} pending_retry_seconds={retry_after}", flush=True)
                break
            attempted += len(claimed)
            futures = [pool.submit(
                _process_claimed_candidate, candidate, url_candidate=is_url,
                client=client, max_bytes=max_bytes, allowlist=allowlist,
                source_max_bytes=source_max_bytes, max_parallel_media=parallelism,
            ) for candidate, is_url in claimed]
            for future in futures:
                outcome = future.result()
                if outcome == "qualified":
                    qualified += 1
                elif outcome == "failed":
                    failed += 1
                else:
                    skipped += 1
                print(f"stage=candidate_result outcome={outcome} qualified={qualified}/{target_count}", flush=True)
    reached_target = qualified >= target_count
    print(json.dumps({
        "ok": failed == 0,
        "target": target_count, "qualified": qualified, "attempted": attempted,
        "skipped": skipped, "failed": failed, "reached_target": reached_target,
        "queue_exhausted": queue_exhausted,
    }))
    return 0 if failed == 0 else 1

def main() -> int:
    commands = {"discover", "submit-discovery", "discover-browser", "submit-browser-discovery", "run", "repair-thumbnails"}
    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        print(
            "usage: python -m processor.cli "
            "{discover|submit-discovery|discover-browser|submit-browser-discovery|run|repair-thumbnails}",
            file=sys.stderr,
        )
        return 2
    mode = sys.argv[1]
    if mode == "run":
        return _run_queued_processing()
    if mode == "repair-thumbnails":
        return _run_thumbnail_repairs()
    if mode in {"discover-browser", "submit-browser-discovery"}:
        from processor.browser_cli import run_browser_discovery

        return run_browser_discovery(submit=mode == "submit-browser-discovery")
    return _run_local_discovery(submit=mode == "submit-discovery")


if __name__ == "__main__":
    raise SystemExit(main())
