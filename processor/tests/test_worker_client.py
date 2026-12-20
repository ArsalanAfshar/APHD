from __future__ import annotations

from processor.worker_client import WorkerClient


class FakeResponse:
    status_code = 200
    text = ""

    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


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


def test_claim_candidate_returns_none_when_queue_empty(monkeypatch):
    monkeypatch.setenv("WORKER_BASE_URL", "https://worker.example")
    monkeypatch.setenv("PROCESSOR_API_KEY", "key")
    monkeypatch.setattr(
        "processor.worker_client.requests.post",
        lambda *_args, **_kwargs: FakeResponse({"ok": True, "candidate": None}),
    )
    assert WorkerClient().claim_candidate() is None
