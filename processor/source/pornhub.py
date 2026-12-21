from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from processor.source.cookies import cookiefile_from_env

try:
    from yt_dlp.networking.impersonate import ImpersonateTarget
except ImportError:  # Keep the local browser-only discovery entry point yt-dlp-free.
    CHROME_IMPERSONATION = None
else:
    CHROME_IMPERSONATION = ImpersonateTarget(client="chrome")


class SourceRejected(ValueError):
    """The URL or source metadata did not meet the explicit authorization policy."""


@dataclass(frozen=True)
class MediaMetadata:
    external_id: str
    canonical_url: str
    title: str
    creator_id: str
    description: str | None
    published_at: str | None
    duration_seconds: int | None
    quality: str | None
    mime_type: str | None
    estimated_size: int | None
    raw: dict[str, Any]


def validate_pornhub_url(url: str) -> None:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (host == "pornhub.com" or host.endswith(".pornhub.com")):
        raise SourceRejected("Only HTTPS URLs on pornhub.com are accepted")
    if parsed.username or parsed.password:
        raise SourceRejected("URLs containing embedded credentials are rejected")
    if parsed.port not in (None, 443):
        raise SourceRejected("Non-standard ports are rejected")


class PornhubAdapter:
    """Metadata adapter; optionally reads a user-provided cookie file from its environment."""

    def __init__(self, timeout: int = 30):
        self.options = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": True,
            "socket_timeout": timeout,
            "retries": 2,
            "fragment_retries": 2,
            # Use curl-cffi's Chrome TLS/client fingerprint for Pornhub's requests.
            "impersonate": CHROME_IMPERSONATION,
            "ignoreerrors": False,
            "cookiefile": cookiefile_from_env(),
            "cookiesfrombrowser": None,
        }

    def inspect(self, url: str) -> MediaMetadata:
        validate_pornhub_url(url)
        try:
            import yt_dlp
        except ImportError as error:
            raise RuntimeError("yt-dlp is required for metadata inspection and downloads") from error
        with yt_dlp.YoutubeDL(self.options) as ydl:
            info = ydl.extract_info(url, download=False)
        if not isinstance(info, dict):
            raise SourceRejected("The page did not provide a single media item")
        extractor = str(info.get("extractor_key") or info.get("extractor") or "").lower()
        if "pornhub" not in extractor:
            raise SourceRejected("The URL was not resolved by yt-dlp's Pornhub extractor")
        creator_id = str(info.get("uploader_id") or info.get("channel_id") or "").strip()
        media_id = str(info.get("id") or "").strip()
        if not creator_id or not media_id:
            raise SourceRejected("Stable creator and media identifiers are required; refusing ambiguous media")
        canonical = str(info.get("webpage_url") or url)
        validate_pornhub_url(canonical)
        formats = info.get("formats") or []
        heights = [int(f["height"]) for f in formats if isinstance(f, dict) and f.get("height")]
        quality = f"{max(heights)}p" if heights else None
        mime = str(info.get("mime_type") or "video/mp4")
        size = info.get("filesize") or info.get("filesize_approx")
        return MediaMetadata(
            external_id=media_id,
            canonical_url=canonical,
            title=str(info.get("title") or media_id)[:500],
            creator_id=creator_id,
            description=(str(info.get("description"))[:3000] if info.get("description") else None),
            published_at=str(info.get("upload_date")) if info.get("upload_date") else None,
            duration_seconds=int(info["duration"]) if info.get("duration") else None,
            quality=quality,
            mime_type=mime,
            estimated_size=int(size) if size else None,
            raw=info,
        )


def metadata_for_test(info: dict[str, Any], original_url: str) -> MediaMetadata:
    """Pure mapper used by unit tests; production always goes through inspect()."""
    validate_pornhub_url(original_url)
    extractor = str(info.get("extractor_key") or info.get("extractor") or "").lower()
    creator_id = str(info.get("uploader_id") or info.get("channel_id") or "").strip()
    media_id = str(info.get("id") or "").strip()
    if "pornhub" not in extractor or not creator_id or not media_id:
        raise SourceRejected("Unrecognized or incomplete Pornhub metadata")
    return MediaMetadata(
        external_id=media_id,
        canonical_url=str(info.get("webpage_url") or original_url),
        title=str(info.get("title") or media_id),
        creator_id=creator_id,
        description=info.get("description"),
        published_at=info.get("upload_date"),
        duration_seconds=int(info["duration"]) if info.get("duration") else None,
        quality=None,
        mime_type="video/mp4",
        estimated_size=info.get("filesize") or info.get("filesize_approx"),
        raw=info,
    )
