from __future__ import annotations

import json
import os
import sys

from dotenv import load_dotenv

load_dotenv()

from processor.source.browser_discovery import (
    DEFAULT_CREATOR_RANKING_URLS,
    default_discovery_state_path,
    discover_ranked_creator_urls_with_chromium,
    record_submitted_urls,
)
from processor.source.discovery import DiscoveryConfig
from processor.worker_client import WorkerClient

MAX_WORKER_URL_BATCH = 200


def _creator_ranking_urls() -> tuple[str, ...]:
    raw = os.environ.get("PORN_CREATOR_RANKING_URLS", "")
    if not raw.strip():
        return DEFAULT_CREATOR_RANKING_URLS
    return tuple(item.strip() for line in raw.splitlines() for item in line.split(",") if item.strip())


def run_browser_discovery(*, submit: bool) -> int:
    try:
        if submit and (not os.environ.get("WORKER_BASE_URL") or not os.environ.get("PROCESSOR_API_KEY")):
            raise ValueError("Set WORKER_BASE_URL and PROCESSOR_API_KEY in the local .env file before submitting")
        requested_scan = int(os.environ.get("MAX_DISCOVERY_SCAN", "200"))
        if requested_scan < 1:
            raise ValueError("MAX_DISCOVERY_SCAN must be at least 1")
        max_scan = min(requested_scan, MAX_WORKER_URL_BATCH)
        if requested_scan > max_scan:
            print(
                f"MAX_DISCOVERY_SCAN capped at {MAX_WORKER_URL_BATCH}; the Worker accepts at most "
                "200 URLs per submission.",
                file=sys.stderr,
                flush=True,
            )
        ranking_urls = _creator_ranking_urls()
        max_creators = int(os.environ.get("DISCOVERY_MAX_CREATORS", "40"))
        per_creator_limit = int(os.environ.get("DISCOVERY_URLS_PER_CREATOR", "5"))
        lookahead = int(os.environ.get("DISCOVERY_CREATOR_LOOKAHEAD", "20"))
        state_path = default_discovery_state_path()
        config = DiscoveryConfig(
            max_results=max_scan,
            max_scan=max_scan,
            discovery_urls=ranking_urls,
        )
        urls = discover_ranked_creator_urls_with_chromium(
            config,
            ranking_urls=ranking_urls,
            state_path=state_path,
            max_creators=max_creators,
            per_creator_limit=per_creator_limit,
            lookahead_per_creator=lookahead,
            age_wait_seconds=int(os.environ.get("CHROME_AGE_WAIT_SECONDS", "180")),
        )
    except Exception as error:
        print(f"browser_discovery_failed={type(error).__name__}: {error}", file=sys.stderr)
        return 1

    for url in urls:
        print(json.dumps({"url": url}, ensure_ascii=False))
    summary = {
        "ok": True,
        "browser_urls": len(urls),
        "scan_limit": max_scan,
        "creator_limit": max_creators,
        "per_creator_limit": per_creator_limit,
    }
    if not submit:
        print(json.dumps({**summary, "submitted": False}))
        return 0

    try:
        result = WorkerClient().submit_discovery_urls(urls)
    except Exception as error:
        print(f"discovery_submit_failed={type(error).__name__}: {error}", file=sys.stderr)
        return 1
    try:
        record_submitted_urls(urls, state_path)
    except Exception as error:
        print(f"discovery_state_save_warning={type(error).__name__}: next run may report Worker duplicates", file=sys.stderr)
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
