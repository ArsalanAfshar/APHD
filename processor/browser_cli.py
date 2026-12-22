from __future__ import annotations

import json
import os
import sys

from dotenv import load_dotenv

load_dotenv()

from processor.source.discovery import (
    DEFAULT_DISCOVERY_URLS,
    MAX_SCAN_HARD_LIMIT,
    DiscoveryConfig,
    find_popular_recent_from_urls,
)
from processor.source.pornhub import PornhubAdapter
from processor.worker_client import WorkerClient


def _discovery_urls() -> tuple[str, ...]:
    raw = os.environ.get("PORN_DISCOVERY_URLS", "")
    if not raw.strip():
        return DEFAULT_DISCOVERY_URLS
    return tuple(item.strip() for line in raw.splitlines() for item in line.split(",") if item.strip())


def run_browser_discovery(*, submit: bool) -> int:
    from processor.source.browser_discovery import discover_with_chromium

    try:
        if submit and (not os.environ.get("WORKER_BASE_URL") or not os.environ.get("PROCESSOR_API_KEY")):
            raise ValueError("Set WORKER_BASE_URL and PROCESSOR_API_KEY in the local .env file before submitting")
        allowlist = {
            item.strip()
            for item in os.environ.get("PH_AUTHORIZED_CREATOR_IDS", "").split(",")
            if item.strip()
        }
        if not allowlist:
            raise ValueError("PH_AUTHORIZED_CREATOR_IDS must contain authorized Creator IDs")
        batch_size = int(os.environ.get("DISCOVERY_BATCH_SIZE", "100"))
        max_scan = int(os.environ.get("MAX_DISCOVERY_SCAN", str(MAX_SCAN_HARD_LIMIT)))
        if not 1 <= batch_size <= 200:
            raise ValueError("DISCOVERY_BATCH_SIZE must be between 1 and 200")
        if not batch_size <= max_scan <= MAX_SCAN_HARD_LIMIT:
            raise ValueError(f"MAX_DISCOVERY_SCAN must be between DISCOVERY_BATCH_SIZE and {MAX_SCAN_HARD_LIMIT}")
        config = DiscoveryConfig(
            min_views=int(os.environ.get("MIN_VIEWS", "50000")),
            max_age_days=int(os.environ.get("MAX_VIDEO_AGE_DAYS", "30")),
            max_results=batch_size,
            max_scan=max_scan,
            discovery_urls=_discovery_urls(),
        )
        urls = discover_with_chromium(
            config,
            age_wait_seconds=int(os.environ.get("CHROME_AGE_WAIT_SECONDS", "180")),
        )
        print(
            f"Checking up to {len(urls)} Chrome-discovered URLs locally against the configured "
            "views, publication-age, public/free, quality, and creator-allowlist filters.",
            file=sys.stderr,
            flush=True,
        )
        candidates = find_popular_recent_from_urls(
            PornhubAdapter(),
            urls,
            config,
            creator_allowlist=allowlist,
            progress=lambda checked, total: print(f"metadata_checked={checked}/{total}", file=sys.stderr, flush=True),
        )
    except Exception as error:
        print(f"browser_discovery_failed={type(error).__name__}: {error}", file=sys.stderr)
        return 1

    eligible_urls = [item.canonical_url for item in candidates]
    for item in candidates:
        print(json.dumps({
            "id": item.external_id,
            "creator_id": item.creator_id,
            "title": item.title,
            "url": item.canonical_url,
            "views": item.raw.get("view_count"),
            "published_at": item.published_at,
            "quality": item.quality,
        }, ensure_ascii=False))
    summary = {
        "ok": True,
        "browser_urls": len(urls),
        "eligible": len(eligible_urls),
        "target": batch_size,
        "scan_limit": max_scan,
        "target_met": len(eligible_urls) >= batch_size,
    }
    if not submit:
        print(json.dumps({**summary, "submitted": False}))
        return 0
    if not eligible_urls:
        print(json.dumps({**summary, "submitted": 0}))
        return 0

    try:
        result = WorkerClient().submit_discovery_urls(eligible_urls)
    except Exception as error:
        print(f"discovery_submit_failed={type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(json.dumps({**summary, **result}))
    return 0


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in {"discover-browser", "submit-browser-discovery"}:
        print(
            "usage: python -m processor.browser_cli {discover-browser|submit-browser-discovery}",
            file=sys.stderr,
        )
        return 2
    return run_browser_discovery(submit=sys.argv[1] == "submit-browser-discovery")


if __name__ == "__main__":
    raise SystemExit(main())
