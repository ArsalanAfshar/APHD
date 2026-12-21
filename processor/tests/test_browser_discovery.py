from __future__ import annotations

from pathlib import Path

from playwright import sync_api

from processor.source.browser_discovery import default_browser_profile_dir, discover_with_chromium
from processor.source.discovery import DiscoveryConfig


def test_browser_profile_defaults_outside_repository(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("PH_BROWSER_PROFILE_DIR", raising=False)
    assert default_browser_profile_dir() == tmp_path / "APHD" / "DiscoveryChromeProfile"


def test_browser_profile_can_be_overridden(monkeypatch, tmp_path: Path):
    configured = tmp_path / "custom-profile"
    monkeypatch.setenv("PH_BROWSER_PROFILE_DIR", str(configured))
    assert default_browser_profile_dir() == configured


def test_browser_discovery_returns_only_deduplicated_video_urls(monkeypatch, tmp_path):
    class FakeResponse:
        status = 200

    class FakeLocator:
        def evaluate_all(self, _script):
            return [
                "/view_video.php?viewkey=video1",
                "https://www.pornhub.com/view_video.php?viewkey=video1",
                "https://example.com/view_video.php?viewkey=bad",
            ]

    class FakePage:
        def goto(self, _url, **_kwargs):
            return FakeResponse()

        def wait_for_function(self, _script, **_kwargs):
            return None

        def locator(self, _selector):
            return FakeLocator()

    class FakeContext:
        pages = [FakePage()]
        closed = False

        def close(self):
            self.closed = True

    context = FakeContext()

    class FakeChromium:
        def launch_persistent_context(self, **_kwargs):
            return context

    class FakePlaywright:
        chromium = FakeChromium()

    class FakePlaywrightManager:
        def __enter__(self):
            return FakePlaywright()

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(sync_api, "sync_playwright", lambda: FakePlaywrightManager())
    config = DiscoveryConfig(max_results=1, max_scan=2, discovery_urls=("https://www.pornhub.com/video?o=mr",))
    urls = discover_with_chromium(config, profile_dir=tmp_path / "chrome-profile")
    assert urls == ["https://www.pornhub.com/view_video.php?viewkey=video1"]
    assert context.closed is True
