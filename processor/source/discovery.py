from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import re
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, quote, urlparse

from processor.source.cookies import cookiefile_from_env
from processor.source.pornhub import (
    CHROME_IMPERSONATION,
    MediaMetadata,
    PornhubAdapter,
    SourceRejected,
    validate_pornhub_url,
)

MIN_VIEWS_DEFAULT = 50_000
MAX_AGE_DAYS_DEFAULT = 30
MAX_RESULTS_DEFAULT = 200
MAX_RESULTS_HARD_LIMIT = 200
MAX_SCAN_DEFAULT = 1200
MAX_SCAN_HARD_LIMIT = 1200
MIN_HEIGHT = 360
MAX_HEIGHT = 720
MAX_CONSECUTIVE_TRANSPORT_FAILURES = 3
_DISCOVERY_SORTS = ("mr", "mv", "tr", "cm", "ht", "lg")
DEFAULT_DISCOVERY_URLS = tuple(
    f"https://www.pornhub.com/video?o={sort}&page={page}"
    for page in range(1, 11)
    for sort in _DISCOVERY_SORTS
)


@dataclass(frozen=True)
class DiscoveryConfig:
    min_views: int = MIN_VIEWS_DEFAULT
    max_age_days: int = MAX_AGE_DAYS_DEFAULT
    max_results: int = MAX_RESULTS_DEFAULT
    max_scan: int = MAX_SCAN_DEFAULT
    discovery_urls: tuple[str, ...] = DEFAULT_DISCOVERY_URLS

    def validate(self) -> None:
        if self.min_views < MIN_VIEWS_DEFAULT:
            raise ValueError(f"MIN_VIEWS cannot be lower than {MIN_VIEWS_DEFAULT}")
        if not 1 <= self.max_age_days <= MAX_AGE_DAYS_DEFAULT:
            raise ValueError(f"MAX_VIDEO_AGE_DAYS must be between 1 and {MAX_AGE_DAYS_DEFAULT}")
        if not 1 <= self.max_results <= MAX_RESULTS_DEFAULT:
            raise ValueError(f"MAX_ITEMS_PER_RUN must be between 1 and {MAX_RESULTS_DEFAULT}")
        if not self.max_results <= self.max_scan <= MAX_SCAN_HARD_LIMIT:
            raise ValueError(f"MAX_DISCOVERY_SCAN must be between MAX_ITEMS_PER_RUN and {MAX_SCAN_HARD_LIMIT}")
        if not self.discovery_urls:
            raise ValueError("At least one public Pornhub listing URL is required")
        for url in self.discovery_urls:
            validate_pornhub_url(url)


def _video_url(entry: dict[str, Any]) -> str | None:
    raw = entry.get("webpage_url") or entry.get("original_url") or entry.get("url")
    if isinstance(raw, str) and raw:
        parsed = urlparse(raw)
        if not parsed.scheme and raw.startswith("/"):
            raw = "https://www.pornhub.com" + raw
        elif parsed.scheme == "http":
            raw = "https://" + raw[len("http://"):]
        try:
            validate_pornhub_url(raw)
            parsed = urlparse(raw)
            query = parse_qs(parsed.query)
            viewkey = (query.get("viewkey") or [None])[0]
            if viewkey and re.fullmatch(r"[A-Za-z0-9_-]+", viewkey):
                return f"https://www.pornhub.com/view_video.php?viewkey={quote(viewkey, safe='')}"
            embed = re.fullmatch(r"/embed/([A-Za-z0-9_-]+)/?", parsed.path)
            if embed:
                return f"https://www.pornhub.com/view_video.php?viewkey={quote(embed.group(1), safe='')}"
        except (SourceRejected, ValueError):
            return None
    video_id = str(entry.get("id") or "").strip()
    if video_id and re.fullmatch(r"[A-Za-z0-9_-]+", video_id):
        return f"https://www.pornhub.com/view_video.php?viewkey={quote(video_id, safe='')}"
    return None


def _listing_entries(
    url: str,
    limit: int,
    ydl_factory: Callable[..., Any] | None = None,
) -> Iterable[dict[str, Any]]:
    if ydl_factory is None:
        import yt_dlp

        ydl_factory = yt_dlp.YoutubeDL
    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": False,
        "extract_flat": "in_playlist",
        "playlistend": limit,
        "socket_timeout": 30,
        "retries": 1,
        "impersonate": CHROME_IMPERSONATION,
        "ignoreerrors": False,
        "cookiefile": cookiefile_from_env(),
        "cookiesfrombrowser": None,
    }
    with ydl_factory(options) as ydl:
        result = ydl.extract_info(url, download=False)
    if not isinstance(result, dict):
        return ()
    entries = result.get("entries")
    if entries is None:
        return (result,)
    found: list[dict[str, Any]] = []
    for item in entries:
        if isinstance(item, dict):
            found.append(item)
            if len(found) >= limit:
                break
    return found


def discover_video_urls(
    config: DiscoveryConfig,
    *,
    ydl_factory: Callable[..., Any] | None = None,
) -> list[str]:
    """Discover a bounded number of video URLs from public listing pages only."""
    config.validate()
    seen: set[str] = set()
    urls: list[str] = []
    per_listing_limit = max(1, (config.max_scan + len(config.discovery_urls) - 1) // len(config.discovery_urls))
    for listing_url in config.discovery_urls:
        if len(urls) >= config.max_scan:
            break
        try:
            entries = _listing_entries(listing_url, per_listing_limit, ydl_factory)
        except Exception:
            continue
        for entry in entries:
            direct = _video_url(entry)
            if direct and direct not in seen:
                seen.add(direct)
                urls.append(direct)
                if len(urls) >= config.max_scan:
                    break
    if not urls:
        raise SourceRejected("No video URLs were returned by the configured public listing pages")
    return urls


def _published_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        if len(value) == 8 and value.isdigit():
            return datetime.strptime(value, "%Y%m%d").date()
        return date.fromisoformat(value[:10])
    except (TypeError, ValueError):
        return None


def _is_transport_failure(error: Exception) -> bool:
    message = str(error).lower()
    return any(marker in message for marker in (
        "curl: (56)",
        "connection closed abruptly",
        "transporterror",
    ))


def find_popular_recent_from_urls(
    adapter: PornhubAdapter,
    urls: Iterable[str],
    config: DiscoveryConfig,
    *,
    now: datetime | None = None,
    progress: Callable[[int, int], None] | None = None,
    creator_allowlist: set[str] | None = None,
) -> list[MediaMetadata]:
    """Inspect an already-discovered bounded URL set and enforce all media filters."""
    config.validate()
    today = (now or datetime.now(timezone.utc)).date()
    inspected: dict[str, MediaMetadata] = {}
    inspection_failures = 0
    consecutive_transport_failures = 0
    last_error: Exception | None = None
    bounded_urls = list(urls)[: config.max_scan]
    for index, url in enumerate(bounded_urls, start=1):
        try:
            metadata = adapter.inspect(url)
        except Exception as error:
            inspection_failures += 1
            last_error = error
            if _is_transport_failure(error):
                consecutive_transport_failures += 1
                if consecutive_transport_failures >= MAX_CONSECUTIVE_TRANSPORT_FAILURES:
                    if progress:
                        progress(index, len(bounded_urls))
                    raise SourceRejected(
                        f"Stopped after {consecutive_transport_failures} consecutive connection failures while "
                        f"checking {index}/{len(bounded_urls)} videos (last error: {type(error).__name__}: {error}). "
                        "No candidates were submitted; check the local network/session and retry later."
                    ) from error
            else:
                consecutive_transport_failures = 0
            if progress and (index % 10 == 0 or index == len(bounded_urls)):
                progress(index, len(bounded_urls))
            continue
        consecutive_transport_failures = 0
        if progress and (index % 10 == 0 or index == len(bounded_urls)):
            progress(index, len(bounded_urls))
        if metadata.external_id in inspected:
            continue
        if creator_allowlist is not None and "*" not in creator_allowlist and metadata.creator_id not in creator_allowlist:
            continue
        info = metadata.raw
        availability = str(info.get("availability") or "public").lower()
        if availability not in {"public", "free"}:
            continue
        if any(info.get(flag) is True for flag in ("is_private", "is_paid", "requires_subscription", "is_locked")):
            continue
        view_count = info.get("view_count")
        published = _published_date(metadata.published_at)
        if type(view_count) is not int or view_count < config.min_views or published is None:
            continue
        age_days = (today - published).days
        if age_days < 0 or age_days > config.max_age_days:
            continue
        formats = info.get("formats") or []
        if not any(
            isinstance(item, dict) and isinstance(item.get("height"), (int, float))
            and MIN_HEIGHT <= int(item["height"]) <= MAX_HEIGHT
            for item in formats
        ):
            continue
        inspected[metadata.external_id] = metadata
    if not inspected and inspection_failures and last_error is not None:
        raise SourceRejected(
            f"yt-dlp could not inspect any of {len(bounded_urls)} browser-discovered URLs; "
            f"last error: {type(last_error).__name__}: {last_error}"
        )
    ranked = sorted(
        inspected.values(),
        key=lambda item: (int(item.raw.get("view_count") or 0), item.published_at or ""),
        reverse=True,
    )
    return ranked[: config.max_results]


def find_popular_recent(
    adapter: PornhubAdapter,
    config: DiscoveryConfig,
    *,
    now: datetime | None = None,
    ydl_factory: Callable[..., Any] | None = None,
) -> list[MediaMetadata]:
    """Discover listing URLs, enforce filters, and rank recent popular media."""
    config.validate()
    urls = discover_video_urls(config, ydl_factory=ydl_factory)
    return find_popular_recent_from_urls(adapter, urls, config, now=now)
