from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import datetime, timezone

import pytest

from processor.source.discovery import (
    DEFAULT_DISCOVERY_URLS,
    DiscoveryConfig,
    _video_url,
    _listing_entries,
    discover_video_urls,
    find_popular_recent,
    find_popular_recent_from_urls,
)
from processor.source.pornhub import MediaMetadata, SourceRejected


class FakeYDL(AbstractContextManager):
    def __init__(self, options, listings):
        self.listings = listings

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def extract_info(self, url, download=False):
        return {"entries": self.listings[url]}


def factory_for(listings):
    return lambda options: FakeYDL(options, listings)


def test_default_discovery_spans_multiple_sorts_and_pages():
    assert len(DEFAULT_DISCOVERY_URLS) >= 12
    assert {"mr", "mv", "tr", "cm", "ht", "lg"}.issubset({
        url.split("o=", 1)[1].split("&", 1)[0] for url in DEFAULT_DISCOVERY_URLS
    })
    assert {str(page) for page in range(1, 11)}.issubset({
        url.split("page=", 1)[1] for url in DEFAULT_DISCOVERY_URLS
    })


def test_video_urls_are_canonicalized_and_tracking_parameters_removed():
    assert _video_url({"webpage_url": "https://www.pornhub.com/embed/video_123?campaign=x"}) == (
        "https://www.pornhub.com/view_video.php?viewkey=video_123"
    )
    assert _video_url({"webpage_url": "https://www.pornhub.com/view_video.php?viewkey=video_123&campaign=x"}) == (
        "https://www.pornhub.com/view_video.php?viewkey=video_123"
    )


def test_discovery_scans_multiple_public_lists_and_deduplicates():
    urls = ("https://www.pornhub.com/video?o=mr", "https://www.pornhub.com/video?o=mv")
    listings = {
        urls[0]: [{"id": "a"}, {"id": "b"}],
        urls[1]: [{"id": "b"}, {"id": "c"}],
    }
    config = DiscoveryConfig(max_results=2, max_scan=4, discovery_urls=urls)
    found = discover_video_urls(config, ydl_factory=factory_for(listings))
    assert found == [
        "https://www.pornhub.com/view_video.php?viewkey=a",
        "https://www.pornhub.com/view_video.php?viewkey=b",
        "https://www.pornhub.com/view_video.php?viewkey=c",
    ]


def test_listing_uses_optional_cookie_file(monkeypatch, tmp_path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("cookie jar", encoding="utf-8")
    monkeypatch.setenv("PORN_COOKIES_FILE", str(cookie_file))
    seen = {}

    class CaptureYDL(FakeYDL):
        def __init__(self, options, listings):
            seen.update(options)
            super().__init__(options, listings)

    _listing_entries(
        "https://www.pornhub.com/video?o=mr", 1,
        lambda options: CaptureYDL(options, {"https://www.pornhub.com/video?o=mr": [{"id": "v1"}]}),
    )
    assert seen["cookiefile"] == str(cookie_file)
    assert seen["cookiesfrombrowser"] is None
    assert str(seen["impersonate"]) == "chrome"


def test_discovery_rejects_non_pornhub_listing():
    config = DiscoveryConfig(discovery_urls=("https://example.com/video",))
    with pytest.raises(SourceRejected):
        discover_video_urls(config, ydl_factory=factory_for({}))


class FakeAdapter:
    def __init__(self, infos):
        self.infos = infos

    def inspect(self, url):
        info = self.infos[url]
        return MediaMetadata(
            external_id=info["id"], canonical_url=url, title=info["title"], creator_id="creator",
            description=None, published_at=info.get("upload_date"), duration_seconds=None,
            quality="720p", mime_type="video/mp4", estimated_size=None, raw=info,
        )


def test_popular_recent_filters_then_ranks_candidates():
    listing = "https://www.pornhub.com/video?o=mr"
    candidates = [{"id": key} for key in ("high", "low", "old", "private", "low_quality")]
    urls = {key: f"https://www.pornhub.com/view_video.php?viewkey={key}" for key in ("high", "low", "old", "private", "low_quality")}
    infos = {
        urls["high"]: {"id": "high", "title": "High", "view_count": 90000, "upload_date": "20260625", "formats": [{"height": 720}]},
        urls["low"]: {"id": "low", "title": "Low", "view_count": 50000, "upload_date": "20260625", "formats": [{"height": 360}]},
        urls["old"]: {"id": "old", "title": "Old", "view_count": 900000, "upload_date": "20260501", "formats": [{"height": 720}]},
        urls["private"]: {"id": "private", "title": "Private", "view_count": 900000, "upload_date": "20260625", "availability": "subscriber_only", "formats": [{"height": 720}]},
        urls["low_quality"]: {"id": "low_quality", "title": "Low quality", "view_count": 900000, "upload_date": "20260625", "formats": [{"height": 1080}]},
    }
    config = DiscoveryConfig(max_results=2, max_scan=5, discovery_urls=(listing,))
    result = find_popular_recent(
        FakeAdapter(infos), config, now=datetime(2026, 6, 30, tzinfo=timezone.utc),
        ydl_factory=factory_for({listing: candidates}),
    )
    assert [item.external_id for item in result] == ["high", "low"]


def test_url_discovery_batch_allows_200_and_rejects_more():
    DiscoveryConfig(max_results=200, max_scan=1200).validate()
    with pytest.raises(ValueError):
        DiscoveryConfig(max_results=201, max_scan=250).validate()


def test_local_discovery_can_filter_to_an_authorized_creator():
    url = "https://www.pornhub.com/view_video.php?viewkey=eligible"
    info = {
        url: {
            "id": "eligible", "title": "Eligible", "view_count": 75_000,
            "upload_date": "20260625", "formats": [{"height": 720}],
        }
    }
    config = DiscoveryConfig(max_results=1, max_scan=1, discovery_urls=("https://www.pornhub.com/video?o=mr",))
    result = find_popular_recent_from_urls(
        FakeAdapter(info), [url], config,
        now=datetime(2026, 6, 30, tzinfo=timezone.utc), creator_allowlist={"other-creator"},
    )
    assert result == []


def test_repeated_connection_closures_stop_before_scanning_every_candidate():
    class FailingAdapter:
        calls = 0

        def inspect(self, _url):
            self.calls += 1
            raise RuntimeError("curl: (56) Connection closed abruptly")

    adapter = FailingAdapter()
    config = DiscoveryConfig(max_results=3, max_scan=10, discovery_urls=("https://www.pornhub.com/video?o=mr",))
    with pytest.raises(SourceRejected, match="Stopped after 3 consecutive connection failures"):
        find_popular_recent_from_urls(
            adapter,
            [f"https://www.pornhub.com/view_video.php?viewkey=v{i}" for i in range(10)],
            config,
        )
    assert adapter.calls == 3


def test_minimum_views_and_recency_bounds_cannot_be_weakened():
    with pytest.raises(ValueError):
        DiscoveryConfig(min_views=1).validate()
    with pytest.raises(ValueError):
        DiscoveryConfig(max_age_days=31).validate()
