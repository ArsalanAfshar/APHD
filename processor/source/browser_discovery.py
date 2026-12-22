from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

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


DEFAULT_CREATOR_RANKING_URLS = (
    "https://www.pornhub.com/pornstars?o=mv&page=1",
    "https://www.pornhub.com/pornstars?o=mv&page=2",
)
_CREATOR_PATH = re.compile(r"^/(?:pornstar|model)/([^/?#]+)", re.IGNORECASE)


def default_discovery_state_path() -> Path:
    """Keep submitted-URL memory outside the repository and browser profile."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else Path.home() / ".local" / "share"
    return base / "APHD" / "discovery-state.sqlite3"


def load_submitted_urls(state_path: Path | None = None) -> set[str]:
    path = state_path or default_discovery_state_path()
    if not path.exists():
        return set()
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE IF NOT EXISTS submitted_urls (url TEXT PRIMARY KEY, submitted_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        return {row[0] for row in db.execute("SELECT url FROM submitted_urls")}


def record_submitted_urls(urls: list[str], state_path: Path | None = None) -> None:
    if not urls:
        return
    path = state_path or default_discovery_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE IF NOT EXISTS submitted_urls (url TEXT PRIMARY KEY, submitted_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        db.executemany("INSERT OR IGNORE INTO submitted_urls(url) VALUES (?)", ((url,) for url in urls))


def select_diverse_creator_urls(
    videos_by_creator: list[list[str]],
    *,
    previously_submitted: set[str] | None = None,
    per_creator_limit: int = 5,
    total_limit: int = 200,
) -> list[str]:
    """Select one fresh URL per creator per pass, never exceeding the per-creator cap."""
    if per_creator_limit < 1 or total_limit < 1:
        raise ValueError("URL selection limits must be positive")
    old = previously_submitted or set()
    seen: set[str] = set()
    selected: list[str] = []
    counts = [0] * len(videos_by_creator)
    for _round in range(per_creator_limit):
        for index, videos in enumerate(videos_by_creator):
            if counts[index] >= per_creator_limit:
                continue
            for url in videos:
                if url in old or url in seen:
                    continue
                seen.add(url)
                selected.append(url)
                counts[index] += 1
                break
            if len(selected) >= total_limit:
                return selected
    return selected


def _ranking_profile_url(raw_url: str, base_url: str) -> str | None:
    absolute = urljoin(base_url, raw_url)
    parsed = urlparse(absolute)
    if (parsed.hostname or "").lower().split(".")[-2:] != ["pornhub", "com"]:
        return None
    if not _CREATOR_PATH.match(parsed.path):
        return None
    return urlunparse(("https", parsed.netloc, parsed.path.rstrip("/"), "", "", ""))


def _most_recent_profile_url(profile_url: str, page: int = 1) -> str:
    parsed = urlparse(profile_url)
    query = dict(parse_qsl(parsed.query))
    query["o"] = "mr"
    query["page"] = str(page)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, urlencode(query), ""))


def discover_ranked_creator_urls_with_chromium(
    config: DiscoveryConfig,
    *,
    ranking_urls: tuple[str, ...] = DEFAULT_CREATOR_RANKING_URLS,
    state_path: Path | None = None,
    max_creators: int = 40,
    per_creator_limit: int = 5,
    lookahead_per_creator: int = 20,
    age_wait_seconds: int = 180,
) -> list[str]:
    """Read the most-viewed creator leaderboard, then round-robin newest profile videos."""
    from processor.source.pornhub import validate_pornhub_url

    if not 1 <= max_creators <= 40:
        raise ValueError("max_creators must be between 1 and 40")
    if not 1 <= per_creator_limit <= 20 or lookahead_per_creator < per_creator_limit:
        raise ValueError("Creator URL limits are invalid")
    if not ranking_urls:
        raise ValueError("At least one creator ranking URL is required")
    for url in ranking_urls:
        validate_pornhub_url(url)
    config.validate()
    if not 1 <= age_wait_seconds <= 600:
        raise ValueError("CHROME_AGE_WAIT_SECONDS must be between 1 and 600")

    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise RuntimeError("Playwright is missing; use scripts\\discover-submit.cmd to install it") from error

    creators: list[str] = []
    videos_by_creator: list[list[str]] = []
    previously_submitted = load_submitted_urls(state_path)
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
                "Confirm any age gate manually in the visible browser.",
                flush=True,
            )
            for rank_index, ranking_url in enumerate(ranking_urls):
                try:
                    response = page.goto(ranking_url, wait_until="domcontentloaded", timeout=30_000)
                    if response and response.status >= 400:
                        raise SourceRejected(f"Ranking page returned HTTP {response.status}")
                    page.wait_for_function(
                        "document.querySelectorAll(\"a[href*='/pornstar/'], a[href*='/model/']\").length > 0",
                        timeout=age_wait_seconds * 1000 if rank_index == 0 else 4_000,
                    )
                except (PlaywrightTimeoutError, PlaywrightError, SourceRejected) as error:
                    print(f"creator_ranking_page_skipped={ranking_url}:{type(error).__name__}", flush=True)
                    continue
                hrefs = page.locator("a[href]").evaluate_all("elements => elements.map(a => a.href)")
                for href in hrefs:
                    if not isinstance(href, str):
                        continue
                    profile = _ranking_profile_url(href, ranking_url)
                    if profile and profile not in creators:
                        creators.append(profile)
                        if len(creators) >= max_creators:
                            break
                if len(creators) >= max_creators:
                    break

            if not creators:
                raise SourceRejected(
                    "No creator profile links found on the ranking pages. Check PORN_CREATOR_RANKING_URLS "
                    "and whether the leaderboard page has loaded in Chrome."
                )

            for profile_index, profile_url in enumerate(creators):
                creator_videos: list[str] = []
                seen_for_creator: set[str] = set()
                for profile_page in range(1, 6):
                    try:
                        response = page.goto(
                            _most_recent_profile_url(profile_url, profile_page),
                            wait_until="domcontentloaded",
                            timeout=20_000,
                        )
                        if response and response.status >= 400:
                            break
                        page.wait_for_function(
                            "document.querySelectorAll(\"a[href*='viewkey=']\").length > 0",
                            timeout=4_000,
                        )
                    except (PlaywrightTimeoutError, PlaywrightError):
                        if profile_page == 1:
                            print(f"creator_page_skipped={profile_url}", flush=True)
                        break
                    hrefs = page.locator('a[href*="viewkey="]').evaluate_all(
                        "elements => elements.map(a => a.href)"
                    )
                    for href in hrefs:
                        if not isinstance(href, str):
                            continue
                        candidate = _video_url({"webpage_url": href})
                        if candidate and candidate not in previously_submitted and candidate not in seen_for_creator:
                            seen_for_creator.add(candidate)
                            creator_videos.append(candidate)
                            if len(creator_videos) >= lookahead_per_creator:
                                break
                    if len(creator_videos) >= per_creator_limit or len(creator_videos) >= lookahead_per_creator:
                        break
                videos_by_creator.append(creator_videos)
                if (profile_index + 1) % 10 == 0:
                    print(f"creator_profiles_scanned={profile_index + 1}/{len(creators)}", flush=True)

            fresh = select_diverse_creator_urls(
                videos_by_creator,
                previously_submitted=previously_submitted,
                per_creator_limit=per_creator_limit,
                total_limit=config.max_scan,
            )
            if not fresh:
                raise SourceRejected(
                    "No new creator URLs found; the latest videos from ranked creators may already be submitted."
                )
            selected = set(fresh)
            distribution = [
                f"{urlparse(profile).path.rsplit('/', 1)[-1]}:{sum(url in selected for url in creator_videos)}"
                for profile, creator_videos in zip(creators, videos_by_creator)
                if any(url in selected for url in creator_videos)
            ]
            print(
                f"Ranked creators scanned={len(creators)}; new unique video URLs={len(fresh)}; "
                f"per-creator cap={per_creator_limit}; previously submitted URLs skipped.",
                flush=True,
            )
            print("creator_distribution=" + ",".join(distribution), flush=True)
        finally:
            context.close()
            browser.close()
    return fresh
