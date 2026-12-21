from __future__ import annotations

import json
import os
import sys

from dotenv import load_dotenv

load_dotenv()

from processor.source.discovery import DEFAULT_DISCOVERY_URLS, DiscoveryConfig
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
        batch_size = int(os.environ.get("DISCOVERY_BATCH_SIZE", "200"))
        if not 1 <= batch_size <= 200:
            raise ValueError("DISCOVERY_BATCH_SIZE must be between 1 and 200")
        config = DiscoveryConfig(max_results=batch_size, max_scan=batch_size, discovery_urls=_discovery_urls())
        urls = discover_with_chromium(
            config,
            age_wait_seconds=int(os.environ.get("CHROME_AGE_WAIT_SECONDS", "180")),
        )
    except Exception as error:
        print(f"browser_discovery_failed={type(error).__name__}: {error}", file=sys.stderr)
        return 1

    for url in urls:
        print(json.dumps({"url": url}, ensure_ascii=False))
    if not submit:
        print(json.dumps({"ok": True, "browser_urls": len(urls), "submitted": False}))
        return 0

    try:
        result = WorkerClient().submit_discovery_urls(urls)
    except Exception as error:
        print(f"discovery_submit_failed={type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, "browser_urls": len(urls), **result}))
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
