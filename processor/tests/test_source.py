from __future__ import annotations

import pytest

from processor.source.pornhub import PornhubAdapter, SourceRejected, metadata_for_test, validate_pornhub_url


def test_accepts_pornhub_https_url():
    validate_pornhub_url("https://www.pornhub.com/view_video.php?viewkey=abc123")


@pytest.mark.parametrize("url", [
    "http://www.pornhub.com/view_video.php?viewkey=abc",
    "https://example.com/video",
    "https://pornhub.com.evil.example/video",
    "https://user:pass@pornhub.com/video",
    "https://pornhub.com:8443/video",
])
def test_rejects_noncanonical_or_unsafe_urls(url: str):
    with pytest.raises(SourceRejected):
        validate_pornhub_url(url)


def test_adapter_uses_optional_cookie_file_without_browser_autodetection(monkeypatch, tmp_path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\\n", encoding="utf-8")
    monkeypatch.setenv("PORN_COOKIES_FILE", str(cookie_file))
    adapter = PornhubAdapter()
    assert adapter.options["cookiefile"] == str(cookie_file)
    assert adapter.options["cookiesfrombrowser"] is None
    assert str(adapter.options["impersonate"]) == "chrome"


def test_requires_stable_creator_id_and_pornhub_extractor():
    info = {"extractor_key": "PornHub", "id": "v123", "uploader_id": "creator_1", "title": "Test"}
    result = metadata_for_test(info, "https://www.pornhub.com/view_video.php?viewkey=v123")
    assert result.external_id == "v123"
    assert result.creator_id == "creator_1"
    with pytest.raises(SourceRejected):
        metadata_for_test({"extractor_key": "Other", "id": "1", "uploader_id": "creator"}, "https://www.pornhub.com/x")
