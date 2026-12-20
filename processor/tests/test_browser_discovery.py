from __future__ import annotations

from pathlib import Path

from playwright import sync_api

from processor.source.browser_discovery import _cookie_jar_lines, default_browser_profile_dir, discover_with_chromium
from processor.source.discovery import DiscoveryConfig


def test_cookie_export_keeps_only_pornhub_and_cdn_cookies():
    lines = _cookie_jar_lines([
        {"domain": ".pornhub.com", "path": "/", "secure": True, "httpOnly": True,
         "expires": 12345, "name": "age", "value": "confirmed"},
        {"domain": ".phncdn.com", "path": "/", "secure": True, "httpOnly": False,
         "expires": -1, "name": "cdn", "value": "token"},
        {"domain": ".example.com", "path": "/", "secure": True,
         "expires": 12345, "name": "unrelated", "value": "must-not-export"},
    ])
    assert lines[0] == "# Netscape HTTP Cookie File"
    assert len(lines) == 3
    assert "#HttpOnly_.pornhub.com\tTRUE\t/\tTRUE\t12345\tage\tconfirmed" in lines
    assert ".phncdn.com\tTRUE\t/\tTRUE\t0\tcdn\ttoken" in lines
    assert all("example.com" not in line for line in lines)


def test_browser_profile_defaults_outside_repository(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("PH_BROWSER_PROFILE_DIR", raising=False)
    assert default_browser_profile_dir() == tmp_path / "APHD" / "DiscoveryChromeProfile"


def test_browser_profile_can_be_overridden(monkeypatch, tmp_path: Path):
    configured = tmp_path / "custom-profile"
    monkeypatch.setenv("PH_BROWSER_PROFILE_DIR", str(configured))
    assert default_browser_profile_dir() == configured


def test_browser_discovery_waits_for_visible_links_and_exports_only_source_cookies(monkeypatch, tmp_path):
    class FakeResponse:
        status = 200

    class FakeLocator:
        def evaluate_all(self, _script):
            return ["/view_video.php?viewkey=video1", "https://example.com/view_video.php?viewkey=bad"]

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

        def cookies(self, _urls):
            return [{"domain": ".pornhub.com", "path": "/", "secure": True,
                     "httpOnly": False, "expires": -1, "name": "age", "value": "confirmed"}]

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
    urls, cookie_file = discover_with_chromium(config, profile_dir=tmp_path / "chrome-profile")
    try:
        assert urls == ["https://www.pornhub.com/view_video.php?viewkey=video1"]
        assert "age\tconfirmed" in cookie_file.read_text(encoding="utf-8")
        assert context.closed is True
    finally:
        cookie_file.unlink(missing_ok=True)
