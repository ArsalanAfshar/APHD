from __future__ import annotations

from pathlib import Path

import pytest
from playwright import sync_api

from processor.source.browser_discovery import default_browser_profile_dir, discover_with_chromium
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
    def __init__(self, gate_state=None):
        self.gate_state = gate_state or {"body": "Listing", "controls": []}
        self.hrefs = [
            "/view_video.php?viewkey=video1",
            "https://www.pornhub.com/view_video.php?viewkey=video1",
            "https://example.com/view_video.php?viewkey=bad",
        ]
        self.confirm_clicked = False
        self.frames = [self]

    def goto(self, _url, **_kwargs):
        return FakeResponse()

    def wait_for_function(self, _script, **_kwargs):
        return None

    def evaluate(self, _script):
        return self.gate_state

    def locator(self, selector):
        return FakeLocator(self.hrefs if 'viewkey' in selector else [])


class FakeContext:
    def __init__(self, page):
        self.pages = []
        self.page = page
        self.closed = False
        self.route_handler = None

    def route(self, _pattern, handler):
        self.route_handler = handler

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
    return browser, context


def test_browser_discovery_returns_only_deduplicated_urls_in_hidden_browser(monkeypatch, tmp_path):
    page = FakePage()
    browser, context = fake_playwright(monkeypatch, page)
    config = DiscoveryConfig(max_results=1, max_scan=2, discovery_urls=("https://www.pornhub.com/video?o=mr",))
    urls = discover_with_chromium(config, profile_dir=tmp_path / "unused-profile")
    assert urls == ["https://www.pornhub.com/view_video.php?viewkey=video1"]
    assert context.closed is True
    assert browser.closed is True
    assert context.route_handler is not None


def test_age_gate_shows_only_local_confirmation_then_clicks_gate(monkeypatch):
    page = FakePage({
        "body": "You must be 18 years old or older to enter. I am 18 or older",
        "controls": [{"index": 0, "label": "I am 18 or older"}],
    })
    browser, _context = fake_playwright(monkeypatch, page)
    prompts = []
    config = DiscoveryConfig(max_results=1, max_scan=1, discovery_urls=("https://www.pornhub.com/video?o=mr",))
    result = discover_with_chromium(config, age_confirm=lambda prompt: prompts.append(prompt) or True)
    assert result == ["https://www.pornhub.com/view_video.php?viewkey=video1"]
    assert prompts == ["You must be 18 years old or older to enter."]
    assert browser.closed is True


def test_age_gate_control_in_embedded_frame_is_found_and_confirmed(monkeypatch):
    page = FakePage({"body": "You must be 18 years old or older to enter", "controls": []})
    embedded_frame = FakePage({
        "body": "",
        "controls": [{"index": 0, "label": "I am 18 or older"}],
    })
    page.frames = [page, embedded_frame]
    browser, _context = fake_playwright(monkeypatch, page)
    config = DiscoveryConfig(max_results=1, max_scan=1, discovery_urls=("https://www.pornhub.com/video?o=mr",))
    result = discover_with_chromium(config, age_confirm=lambda _prompt: True)
    assert result == ["https://www.pornhub.com/view_video.php?viewkey=video1"]
    assert browser.closed is True


def test_declining_age_gate_submits_no_urls(monkeypatch):
    page = FakePage({
        "body": "Age verification: 18 or older",
        "controls": [{"index": 0, "label": "I am over 18 - enter"}],
    })
    fake_playwright(monkeypatch, page)
    config = DiscoveryConfig(max_results=1, max_scan=1, discovery_urls=("https://www.pornhub.com/video?o=mr",))
    with pytest.raises(SourceRejected, match="declined"):
        discover_with_chromium(config, age_confirm=lambda _prompt: False)


def test_browser_route_blocks_images_and_media_but_continues_documents(monkeypatch):
    page = FakePage()
    _browser, context = fake_playwright(monkeypatch, page)
    config = DiscoveryConfig(max_results=1, max_scan=1, discovery_urls=("https://www.pornhub.com/video?o=mr",))
    discover_with_chromium(config, age_confirm=lambda _prompt: False)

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


def test_age_gate_without_one_clear_confirmation_control_fails_closed(monkeypatch):
    page = FakePage({"body": "You need to be 18 or older", "controls": []})
    fake_playwright(monkeypatch, page)
    prompts = []
    config = DiscoveryConfig(max_results=1, max_scan=1, discovery_urls=("https://www.pornhub.com/video?o=mr",))
    with pytest.raises(SourceRejected, match="no single safe confirmation"):
        discover_with_chromium(config, age_confirm=lambda prompt: prompts.append(prompt) or True)
    assert prompts == ["You need to be 18 or older"]
