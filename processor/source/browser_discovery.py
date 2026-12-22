from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urljoin

from processor.source.discovery import DiscoveryConfig, _video_url
from processor.source.pornhub import SourceRejected


VISUAL_MEDIA_HIDE_SCRIPT = r"""() => {
  const install = () => {
    if (!document.documentElement || document.getElementById('__aphd_hide_media')) return;
    const style = document.createElement('style');
    style.id = '__aphd_hide_media';
    style.textContent = `
      img, video, audio, picture, canvas, svg, object, embed, [role="img"] {
        visibility: hidden !important;
      }
      *, *::before, *::after { background-image: none !important; }
    `;
    (document.head || document.documentElement).appendChild(style);
  };
  install();
  new MutationObserver(install).observe(document, { childList: true, subtree: true });
}"""


def default_browser_profile_dir() -> Path:
    """Retained for compatibility; discovery does not use a persistent profile."""
    configured = os.environ.get("PH_BROWSER_PROFILE_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
    return base / "APHD" / "DiscoveryChromeProfile"


def _block_visual_media(route) -> None:
    if route.request.resource_type in {"image", "media"}:
        route.abort()
    else:
        route.continue_()


def discover_with_chromium(
    config: DiscoveryConfig,
    *,
    profile_dir: Path | None = None,
    age_wait_seconds: int = 180,
) -> list[str]:
    """Collect listing URLs in visible Chrome while suppressing all visual media."""
    del profile_dir  # No personal or persistent browser profile is used.
    config.validate()
    if not 1 <= age_wait_seconds <= 600:
        raise ValueError("CHROME_AGE_WAIT_SECONDS must be between 1 and 600")

    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise RuntimeError("Playwright is missing; use scripts\\discover-submit.cmd to install it") from error

    listing_candidates: list[list[str]] = []
    urls: list[str] = []
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=False)
        except PlaywrightError as error:
            raise RuntimeError("Could not start visible Google Chrome; install Chrome and retry") from error
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.route("**/*", _block_visual_media)
        context.add_init_script(VISUAL_MEDIA_HIDE_SCRIPT)
        try:
            page = context.new_page()
            print(
                "Chrome is visible. Images, thumbnails, and video are blocked/hidden. "
                "If an age-confirmation page appears, confirm it manually in Chrome."
            )
            listing_errors = 0
            for listing_index, listing_url in enumerate(config.discovery_urls):
                try:
                    response = page.goto(listing_url, wait_until="domcontentloaded", timeout=60_000)
                    status = response.status if response else None
                    if status is not None and status >= 400:
                        raise SourceRejected(f"HTTP {status}")
                    # The first visible page gets the full manual age-gate wait. Other
                    # listings fail fast, so one stale page cannot block the entire scan.
                    wait_ms = age_wait_seconds * 1000 if listing_index == 0 else min(age_wait_seconds * 1000, 10_000)
                    page.wait_for_function(
                        "document.querySelectorAll(\"a[href*='viewkey=']\").length > 0",
                        timeout=wait_ms,
                    )
                except (PlaywrightTimeoutError, PlaywrightError, SourceRejected) as error:
                    listing_errors += 1
                    if listing_index == 0 and isinstance(error, PlaywrightTimeoutError):
                        raise SourceRejected(
                            "No video links appeared before the wait expired; if an age prompt is visible, "
                            "confirm it manually. No URLs were submitted."
                        ) from error
                    print(f"listing_skipped={listing_url}: {type(error).__name__}", flush=True)
                    continue

                raw_hrefs = page.locator('a[href*="viewkey="]').evaluate_all(
                    "elements => elements.map(element => element.getAttribute('href'))"
                )
                page_urls: list[str] = []
                page_seen: set[str] = set()
                for href in raw_hrefs:
                    if not isinstance(href, str):
                        continue
                    candidate = _video_url({"webpage_url": urljoin(listing_url, href)})
                    if candidate and candidate not in page_seen:
                        page_seen.add(candidate)
                        page_urls.append(candidate)
                        if len(page_urls) >= config.max_scan:
                            break
                if page_urls:
                    listing_candidates.append(page_urls)

            # Interleave listings instead of exhausting one list first. This preserves
            # sort/page diversity while allowing duplicates to be skipped and the raw
            # scan to fill up to the configured discovery cap.
            seen: set[str] = set()
            for offset in range(max((len(items) for items in listing_candidates), default=0)):
                for items in listing_candidates:
                    if offset >= len(items):
                        continue
                    candidate = items[offset]
                    if candidate not in seen:
                        seen.add(candidate)
                        urls.append(candidate)
                        if len(urls) >= config.max_scan:
                            break
                if len(urls) >= config.max_scan:
                    break

            if not urls:
                raise SourceRejected(
                    f"No Pornhub video URLs found across {len(config.discovery_urls)} listing pages "
                    f"({listing_errors} pages failed or timed out)"
                )
            print(
                f"Chrome collected {len(urls)} clean unique video URLs "
                f"(limit {config.max_scan}; successful listings {len(listing_candidates)}/{len(config.discovery_urls)}).",
                flush=True,
            )
        finally:
            context.close()
            browser.close()

    return urls
