from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timezone

from processor import browser_cli
from processor.source.pornhub import MediaMetadata


def _metadata(url: str, *, creator_id: str = "creator-1") -> MediaMetadata:
    return MediaMetadata(
        external_id=url.rsplit("=", 1)[-1],
        canonical_url=url,
        title="Eligible video",
        creator_id=creator_id,
        description=None,
        published_at=datetime.now(timezone.utc).date().isoformat(),
        duration_seconds=60,
        quality="720p",
        mime_type="video/mp4",
        estimated_size=None,
        raw={"view_count": 75_000, "formats": [{"height": 720}], "availability": "public"},
    )


class FakeAdapter:
    def inspect(self, url):
        return _metadata(url)


def _prepare_discovery(monkeypatch, urls):
    monkeypatch.setenv("PH_AUTHORIZED_CREATOR_IDS", "creator-1")
    monkeypatch.setattr("processor.source.browser_discovery.discover_with_chromium", lambda *_args, **_kwargs: urls)
    monkeypatch.setattr(browser_cli, "PornhubAdapter", FakeAdapter)


def test_browser_cli_imports_without_yt_dlp_or_telethon():
    script = """
import builtins
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name == 'yt_dlp' or name.startswith('yt_dlp.') or name == 'telethon' or name.startswith('telethon.'):
        raise ModuleNotFoundError(name)
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
import processor.browser_cli
print('browser-cli-ready')
"""
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    assert "browser-cli-ready" in result.stdout


def test_browser_preview_filters_metadata_locally_without_worker(monkeypatch, capsys):
    urls = ["https://www.pornhub.com/view_video.php?viewkey=v1"]
    monkeypatch.setenv("DISCOVERY_BATCH_SIZE", "50")
    _prepare_discovery(monkeypatch, urls)

    class UnexpectedWorkerClient:
        def __init__(self):
            raise AssertionError("preview must not contact the Worker")

    monkeypatch.setattr(browser_cli, "WorkerClient", UnexpectedWorkerClient)
    assert browser_cli.run_browser_discovery(submit=False) == 0
    output = capsys.readouterr().out
    assert '"url": "https://www.pornhub.com/view_video.php?viewkey=v1"' in output
    assert '"eligible": 1' in output
    assert '"target_met": false' in output
    assert "yt-dlp" not in output


def test_browser_submit_requires_worker_credentials_before_opening_browser(monkeypatch, capsys):
    monkeypatch.delenv("WORKER_BASE_URL", raising=False)
    monkeypatch.delenv("PROCESSOR_API_KEY", raising=False)
    monkeypatch.setenv("PH_AUTHORIZED_CREATOR_IDS", "creator-1")
    monkeypatch.setattr(
        "processor.source.browser_discovery.discover_with_chromium",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("browser should not launch")),
    )
    assert browser_cli.run_browser_discovery(submit=True) == 1
    assert "WORKER_BASE_URL" in capsys.readouterr().err


def test_browser_cli_defaults_to_100_eligible_from_1200_scan(monkeypatch):
    monkeypatch.delenv("DISCOVERY_BATCH_SIZE", raising=False)
    monkeypatch.delenv("MAX_DISCOVERY_SCAN", raising=False)
    received = {}
    urls = ["https://www.pornhub.com/view_video.php?viewkey=v1"]

    def fake_discover(config, **_kwargs):
        received["config"] = config
        return urls

    monkeypatch.setenv("PH_AUTHORIZED_CREATOR_IDS", "creator-1")
    monkeypatch.setattr("processor.source.browser_discovery.discover_with_chromium", fake_discover)
    monkeypatch.setattr(browser_cli, "PornhubAdapter", FakeAdapter)
    assert browser_cli.run_browser_discovery(submit=False) == 0
    assert received["config"].max_results == 100
    assert received["config"].max_scan == 1200


def test_browser_submit_sends_only_locally_qualified_urls_to_worker(monkeypatch, capsys):
    urls = ["https://www.pornhub.com/view_video.php?viewkey=v1"]
    monkeypatch.setenv("DISCOVERY_BATCH_SIZE", "50")
    monkeypatch.setenv("WORKER_BASE_URL", "https://worker.example")
    monkeypatch.setenv("PROCESSOR_API_KEY", "test-key")
    _prepare_discovery(monkeypatch, urls)

    class FakeWorkerClient:
        def submit_discovery_urls(self, actual_urls):
            assert actual_urls == urls
            return {"received": 1, "accepted": 1, "duplicates": 0}

    monkeypatch.setattr(browser_cli, "WorkerClient", FakeWorkerClient)
    assert browser_cli.run_browser_discovery(submit=True) == 0
    output = capsys.readouterr().out
    assert '"accepted": 1' in output
    assert '"eligible": 1' in output
    assert "cookie" not in output.lower()
