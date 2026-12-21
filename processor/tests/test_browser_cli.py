from __future__ import annotations

import subprocess
import sys

from processor import browser_cli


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


def test_browser_preview_only_discovers_urls_without_yt_dlp(monkeypatch, capsys):
    urls = ["https://www.pornhub.com/view_video.php?viewkey=v1"]
    monkeypatch.setenv("DISCOVERY_BATCH_SIZE", "50")
    monkeypatch.setattr("processor.source.browser_discovery.discover_with_chromium", lambda *_args, **_kwargs: urls)

    class UnexpectedWorkerClient:
        def __init__(self):
            raise AssertionError("preview must not contact the Worker")

    monkeypatch.setattr(browser_cli, "WorkerClient", UnexpectedWorkerClient)
    assert browser_cli.run_browser_discovery(submit=False) == 0
    output = capsys.readouterr().out
    assert '"url": "https://www.pornhub.com/view_video.php?viewkey=v1"' in output
    assert '"browser_urls": 1' in output
    assert "yt-dlp" not in output


def test_browser_submit_sends_only_urls_to_worker(monkeypatch, capsys):
    urls = ["https://www.pornhub.com/view_video.php?viewkey=v1"]
    monkeypatch.setenv("DISCOVERY_BATCH_SIZE", "50")
    monkeypatch.setattr("processor.source.browser_discovery.discover_with_chromium", lambda *_args, **_kwargs: urls)

    class FakeWorkerClient:
        def submit_discovery_urls(self, actual_urls):
            assert actual_urls == urls
            return {"received": 1, "accepted": 1, "duplicates": 0}

    monkeypatch.setattr(browser_cli, "WorkerClient", FakeWorkerClient)
    assert browser_cli.run_browser_discovery(submit=True) == 0
    output = capsys.readouterr().out
    assert '"accepted": 1' in output
    assert "cookie" not in output.lower()
