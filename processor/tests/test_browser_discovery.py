from __future__ import annotations

from pathlib import Path

import pytest
from playwright import sync_api
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from processor.source.browser_discovery import (
    DEFAULT_CREATOR_RANKING_URLS,
    VISUAL_MEDIA_HIDE_SCRIPT,
    _ranking_profile_url,
    default_browser_profile_dir,
    discover_with_chromium,
    load_submitted_urls,
    record_submitted_urls,
    select_diverse_creator_urls,
)
from processor.source.discovery import DiscoveryConfig
from processor.source.pornhub import SourceRejected


def test_browser_profile_defaults_outside_repository(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("PH_BROWSER_PROFILE_DIR", raising=False)
    assert default_browser_profile_dir() == tmp_path / "APHD" / "DiscoveryChromeProfile"


def test_browser_profile_can_be_overridden(monkeypatch, tmp_path: Path):
    configured = tmp_path / "custom-profile"
    monkeypatch.setenv("PH_BROWSER_PROFILE_DIR", str(configured))
    assert default_browser_profile_dir() == configured


class FakeResponse:
    status = 200


class FakeLocator:
    def __init__(self, hrefs=None):
        self.hrefs = hrefs or []
        self.clicked = False

    def evaluate_all(self, _script):
        return self.hrefs

    def nth(self, _index):
        return self

    def click(self, **_kwargs):
        self.clicked = True


class FakePage:
    def __init__(self, hrefs=None, timeout=False, hrefs_by_url=None):
        self.hrefs = hrefs if hrefs is not None else [
            "/view_video.php?viewkey=video1",
            "https://www.pornhub.com/view_video.php?viewkey=video1",
            "https://example.com/view_video.php?viewkey=bad",
        ]
        self.hrefs_by_url = hrefs_by_url or {}
        self.timeout = timeout
        self.locator_calls = []

    def goto(self, url, **_kwargs):
        self.hrefs = self.hrefs_by_url.get(url, self.hrefs)
        return FakeResponse()

    def wait_for_function(self, _script, **_kwargs):
        if self.timeout:
            raise PlaywrightTimeoutError("timed out")

    def locator(self, selector):
        self.locator_calls.append(selector)
        return FakeLocator(self.hrefs if 'viewkey' in selector else [])


class FakeContext:
    def __init__(self, page):
        self.pages = []
        self.page = page
        self.closed = False
        self.route_handler = None
        self.init_scripts = []

    def route(self, _pattern, handler):
        self.route_handler = handler

    def add_init_script(self, script):
        self.init_scripts.append(script)

    def new_page(self):
        return self.page

    def close(self):
        self.closed = True


class FakeBrowser:
    def __init__(self, context):
        self.context = context
        self.closed = False

    def new_context(self, **_kwargs):
        return self.context

    def close(self):
        self.closed = True


def fake_playwright(monkeypatch, page):
    context = FakeContext(page)
    browser = FakeBrowser(context)

    class FakeChromium:
        launch_options = None

        def launch(self, **kwargs):
            self.launch_options = kwargs
            return browser

    class FakePlaywright:
        chromium = FakeChromium()

    class FakePlaywrightManager:
        def __enter__(self):
            return FakePlaywright()

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(sync_api, "sync_playwright", lambda: FakePlaywrightManager())
    return browser, context, FakePlaywright.chromium


def test_browser_discovery_is_visible_but_hides_visual_media(monkeypatch, tmp_path):
    page = FakePage()
    browser, context, chromium = fake_playwright(monkeypatch, page)
    config = DiscoveryConfig(max_results=1, max_scan=2, discovery_urls=("https://www.pornhub.com/video?o=mr",))
    urls = discover_with_chromium(config, profile_dir=tmp_path / "unused-profile")
    assert urls == ["https://www.pornhub.com/view_video.php?viewkey=video1"]
    assert chromium.launch_options == {"channel": "chrome", "headless": False}
    assert context.closed is True
    assert browser.closed is True
    assert context.route_handler is not None
    assert context.init_scripts == [VISUAL_MEDIA_HIDE_SCRIPT]
    assert "img, video, audio, picture, canvas, svg" in VISUAL_MEDIA_HIDE_SCRIPT
    assert "background-image: none !important" in VISUAL_MEDIA_HIDE_SCRIPT


def test_browser_discovery_fills_200_unique_urls_across_listing_pages(monkeypatch):
    listings = tuple(f"https://www.pornhub.com/video?o=mr&page={page}" for page in range(1, 11))
    links = {
        listing: [f"/view_video.php?viewkey=list{index}_video{video}" for video in range(20)]
        for index, listing in enumerate(listings)
    }
    page = FakePage(hrefs_by_url=links)
    fake_playwright(monkeypatch, page)
    config = DiscoveryConfig(max_results=200, max_scan=200, discovery_urls=listings)

    result = discover_with_chromium(config)

    assert len(result) == 200
    assert len(set(result)) == 200
    assert [result[index].split("viewkey=")[1] for index in range(10)] == [
        f"list{listing}_video0" for listing in range(10)
    ]


def test_age_gate_is_left_for_user_to_confirm_in_visible_page(monkeypatch, capsys):
    page = FakePage()
    browser, _context, _chromium = fake_playwright(monkeypatch, page)
    config = DiscoveryConfig(max_results=1, max_scan=1, discovery_urls=("https://www.pornhub.com/video?o=mr",))
    result = discover_with_chromium(config)
    assert result == ["https://www.pornhub.com/view_video.php?viewkey=video1"]
    assert page.locator_calls == ['a[href*="viewkey="]']
    assert "confirm it manually" in capsys.readouterr().out
    assert browser.closed is True


def test_no_links_after_manual_age_gate_means_no_urls(monkeypatch):
    page = FakePage(hrefs=[], timeout=True)
    browser, _context, _chromium = fake_playwright(monkeypatch, page)
    config = DiscoveryConfig(max_results=1, max_scan=1, discovery_urls=("https://www.pornhub.com/video?o=mr",))
    with pytest.raises(SourceRejected, match="confirm it manually"):
        discover_with_chromium(config)
    assert browser.closed is True


def test_creator_ranking_defaults_to_most_viewed_pages():
    assert all("/pornstars?o=mv&page=" in url for url in DEFAULT_CREATOR_RANKING_URLS)


def test_ranking_profile_links_are_canonicalized_and_external_links_rejected():
    assert _ranking_profile_url("/pornstar/creator-a?campaign=x", "https://www.pornhub.com/pornstars") == (
        "https://www.pornhub.com/pornstar/creator-a"
    )
    assert _ranking_profile_url("https://example.com/pornstar/creator-a", "https://www.pornhub.com/pornstars") is None
    assert _ranking_profile_url("/video?o=mr", "https://www.pornhub.com/pornstars") is None


def test_creator_url_selection_is_round_robin_and_skips_previously_submitted():
    selected = select_diverse_creator_urls(
        [["a1", "a2", "a3"], ["b1", "b2", "b3"]],
        previously_submitted={"a1", "b1"},
        per_creator_limit=2,
        total_limit=4,
    )
    assert selected == ["a2", "b2", "a3", "b3"]


def test_discovery_state_persists_submitted_urls(tmp_path):
    state = tmp_path / "state.sqlite3"
    assert load_submitted_urls(state) == set()
    record_submitted_urls(["url-a", "url-b", "url-a"], state)
    assert load_submitted_urls(state) == {"url-a", "url-b"}


def test_browser_route_blocks_images_and_media_but_continues_documents(monkeypatch):
    page = FakePage()
    _browser, context, _chromium = fake_playwright(monkeypatch, page)
    config = DiscoveryConfig(max_results=1, max_scan=1, discovery_urls=("https://www.pornhub.com/video?o=mr",))
    discover_with_chromium(config)

    class FakeRoute:
        def __init__(self, resource_type):
            self.request = type("Request", (), {"resource_type": resource_type})()
            self.aborted = False
            self.continued = False

        def abort(self):
            self.aborted = True

        def continue_(self):
            self.continued = True

    image = FakeRoute("image")
    media = FakeRoute("media")
    document = FakeRoute("document")
    context.route_handler(image)
    context.route_handler(media)
    context.route_handler(document)
    assert image.aborted and media.aborted
    assert document.continued
