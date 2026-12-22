from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from processor.cli import _transport
from processor.transports.bot_api import BOT_API_UPLOAD_LIMIT, BotApiTransport
from processor.transports.mtproto import MtprotoTransport, _upload_file_parallel, _upload_parallelism


def test_processor_transport_is_mtproto_only(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("UPLOAD_TRANSPORT", "mtproto")
    monkeypatch.setenv("TELEGRAM_API_ID", "12345")
    monkeypatch.setenv("TELEGRAM_API_HASH", "test-hash")
    monkeypatch.setenv("TELEGRAM_MT_SESSION", "test-session")
    assert isinstance(_transport(), MtprotoTransport)


@pytest.mark.parametrize("choice", ["auto", "bot_api"])
def test_processor_rejects_non_mtproto_transport(monkeypatch: pytest.MonkeyPatch, choice: str):
    monkeypatch.setenv("UPLOAD_TRANSPORT", choice)
    with pytest.raises(ValueError, match="must be mtproto"):
        _transport()


def test_mtproto_upload_parallelism_defaults_to_eight(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("TELEGRAM_UPLOAD_PARTS_IN_FLIGHT", raising=False)
    assert _upload_parallelism() == 8


def test_large_mtproto_upload_uses_bounded_parallel_parts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "large.mp4"
    with path.open("wb") as handle:
        handle.truncate(10 * 1024 * 1024 + 1)
    monkeypatch.setenv("TELEGRAM_UPLOAD_PARTS_IN_FLIGHT", "3")

    class FakeClient:
        def __init__(self):
            self.active = 0
            self.max_active = 0
            self.parts: list[int] = []

        async def __call__(self, request):
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            await asyncio.sleep(0.001)
            self.parts.append(request.file_part)
            self.active -= 1
            return True

    client = FakeClient()
    result = asyncio.run(_upload_file_parallel(client, path))

    assert result.parts == 21
    assert result.name == "large.mp4"
    assert sorted(client.parts) == list(range(21))
    assert 1 < client.max_active <= 3


def test_bot_api_rejects_files_over_hosted_upload_limit(tmp_path: Path):
    path = tmp_path / "too-large.bin"
    with path.open("wb") as handle:
        handle.truncate(BOT_API_UPLOAD_LIMIT + 1)
    transport = BotApiTransport(token="test-token")
    with pytest.raises(ValueError, match="50,000,000 bytes"):
        transport.upload(path, chat_id=-100123, caption="fixture")
