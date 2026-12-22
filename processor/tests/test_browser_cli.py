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


def test_browser_preview_collects_raw_urls_without_worker_or_metadata(monkeypatch, capsys):
    urls = ["https://www.pornhub.com/view_video.php?viewkey=v1"]
    monkeypatch.setattr("processor.source.browser_discovery.discover_with_chromium", lambda *_args, **_kwargs: urls)

    class UnexpectedWorkerClient:
        def __init__(self):
            raise AssertionError("preview must not contact the Worker")

    monkeypatch.setattr(browser_cli, "WorkerClient", UnexpectedWorkerClient)
    assert browser_cli.run_browser_discovery(submit=False) == 0
    output = capsys.readouterr().out
    assert '"url": "https://www.pornhub.com/view_video.php?viewkey=v1"' in output
    assert '"browser_urls": 1' in output
    assert "metadata_checked" not in output


def test_browser_submit_requires_worker_credentials_before_opening_browser(monkeypatch, capsys):
    monkeypatch.delenv("WORKER_BASE_URL", raising=False)
    monkeypatch.delenv("PROCESSOR_API_KEY", raising=False)
    monkeypatch.setattr(
        "processor.source.browser_discovery.discover_with_chromium",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("browser should not launch")),
    )
    assert browser_cli.run_browser_discovery(submit=True) == 1
    assert "WORKER_BASE_URL" in capsys.readouterr().err


def test_browser_cli_defaults_to_200_raw_urls(monkeypatch):
    monkeypatch.delenv("MAX_DISCOVERY_SCAN", raising=False)
    received = {}
    urls = ["https://www.pornhub.com/view_video.php?viewkey=v1"]

    def fake_discover(config, **_kwargs):
        received["config"] = config
        return urls

    monkeypatch.setattr("processor.source.browser_discovery.discover_with_chromium", fake_discover)
    assert browser_cli.run_browser_discovery(submit=False) == 0
    assert received["config"].max_results == 200
    assert received["config"].max_scan == 200


def test_browser_scan_is_capped_to_workers_submission_limit(monkeypatch):
    monkeypatch.setenv("MAX_DISCOVERY_SCAN", "250")
    received = {}

    def fake_discover(config, **_kwargs):
        received["config"] = config
        return ["https://www.pornhub.com/view_video.php?viewkey=v1"]

    monkeypatch.setattr("processor.source.browser_discovery.discover_with_chromium", fake_discover)
    assert browser_cli.run_browser_discovery(submit=False) == 0
    assert received["config"].max_scan == 200


def test_browser_submit_sends_raw_urls_to_worker_without_metadata_checks(monkeypatch, capsys):
    urls = [
        "https://www.pornhub.com/view_video.php?viewkey=v1",
        "https://www.pornhub.com/view_video.php?viewkey=v2",
    ]
    monkeypatch.setenv("MAX_DISCOVERY_SCAN", "250")
    monkeypatch.setenv("WORKER_BASE_URL", "https://worker.example")
    monkeypatch.setenv("PROCESSOR_API_KEY", "test-key")
    monkeypatch.setattr("processor.source.browser_discovery.discover_with_chromium", lambda *_args, **_kwargs: urls)

    class FakeWorkerClient:
        def submit_discovery_urls(self, actual_urls):
            assert actual_urls == urls
            return {"received": 2, "accepted": 2, "duplicates": 0}

    monkeypatch.setattr(browser_cli, "WorkerClient", FakeWorkerClient)
    assert browser_cli.run_browser_discovery(submit=True) == 0
    output = capsys.readouterr().out
    assert '"accepted": 2' in output
    assert '"browser_urls": 2' in output
    assert "metadata_checked" not in output
