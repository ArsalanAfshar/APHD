from __future__ import annotations

from processor.worker_client import WorkerClient


class FakeResponse:
    status_code = 200
    text = ""

    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


def test_source_check_omits_unknown_estimated_size(monkeypatch):
    monkeypatch.setenv("WORKER_BASE_URL", "https://worker.example")
    monkeypatch.setenv("PROCESSOR_API_KEY", "key")
    captured = {}

    def fake_post(url, **kwargs):
        captured.update(url=url, **kwargs)
        return FakeResponse({"authorized": True})

    monkeypatch.setattr("processor.worker_client.requests.post", fake_post)
    WorkerClient().check(
        creator_id="creator", external_id="v1",
        canonical_url="https://www.pornhub.com/view_video.php?viewkey=v1",
        estimated_size=None, view_count=50000, published_at="20261220",
    )
    assert captured["url"] == "https://worker.example/internal/media/check"
    assert "estimated_size" not in captured["json"]


def test_source_check_includes_valid_estimated_size(monkeypatch):
    monkeypatch.setenv("WORKER_BASE_URL", "https://worker.example")
    monkeypatch.setenv("PROCESSOR_API_KEY", "key")
    captured = {}
    monkeypatch.setattr(
        "processor.worker_client.requests.post",
        lambda url, **kwargs: (captured.update(url=url, **kwargs) or FakeResponse({"authorized": True})),
    )
    WorkerClient().check(
        creator_id="creator", external_id="v1",
        canonical_url="https://www.pornhub.com/view_video.php?viewkey=v1",
        estimated_size=12345, view_count=50000, published_at="20261220",
    )
    assert captured["json"]["estimated_size"] == 12345


def test_submit_discovery_posts_only_bounded_candidate_manifest(monkeypatch):
    monkeypatch.setenv("WORKER_BASE_URL", "https://worker.example")
    monkeypatch.setenv("PROCESSOR_API_KEY", "key")
    captured = {}

    def fake_post(url, **kwargs):
        captured.update(url=url, **kwargs)
        return FakeResponse({"ok": True, "accepted": 1})

    monkeypatch.setattr("processor.worker_client.requests.post", fake_post)
    result = WorkerClient().submit_discovery([{"creator_id": "creator", "external_id": "v1"}])
    assert result["accepted"] == 1
    assert captured["url"] == "https://worker.example/internal/discovery/submit"
    assert captured["json"]["items"][0]["external_id"] == "v1"
    assert captured["headers"] == {"X-Processor-Key": "key"}


def test_submit_discovery_posts_only_bounded_urls(monkeypatch):
    monkeypatch.setenv("WORKER_BASE_URL", "https://worker.example")
    monkeypatch.setenv("PROCESSOR_API_KEY", "key")
    captured = {}

    def fake_post(url, **kwargs):
        captured.update(url=url, **kwargs)
        return FakeResponse({"ok": True, "accepted": 1})

    monkeypatch.setattr("processor.worker_client.requests.post", fake_post)
    result = WorkerClient().submit_discovery_urls(["https://www.pornhub.com/view_video.php?viewkey=v1"])
    assert result["accepted"] == 1
    assert captured["url"] == "https://worker.example/internal/discovery/urls/submit"
    assert captured["json"] == {"urls": ["https://www.pornhub.com/view_video.php?viewkey=v1"]}
    assert captured["headers"] == {"X-Processor-Key": "key"}


def test_claim_discovery_url_reads_url_only_candidate(monkeypatch):
    monkeypatch.setenv("WORKER_BASE_URL", "https://worker.example")
    monkeypatch.setenv("PROCESSOR_API_KEY", "key")
    expected = {"id": 7, "canonical_url": "https://www.pornhub.com/view_video.php?viewkey=v7"}
    captured = {}

    def fake_post(url, **kwargs):
        captured.update(url=url, **kwargs)
        return FakeResponse({"ok": True, "candidate": expected})

    monkeypatch.setattr("processor.worker_client.requests.post", fake_post)
    assert WorkerClient().claim_discovery_url() == expected
    assert captured["url"] == "https://worker.example/internal/discovery/urls/claim"


def test_claim_candidate_returns_none_when_queue_empty(monkeypatch):
    monkeypatch.setenv("WORKER_BASE_URL", "https://worker.example")
    monkeypatch.setenv("PROCESSOR_API_KEY", "key")
    monkeypatch.setattr(
        "processor.worker_client.requests.post",
        lambda *_args, **_kwargs: FakeResponse({"ok": True, "candidate": None}),
    )
    assert WorkerClient().claim_candidate() is None
