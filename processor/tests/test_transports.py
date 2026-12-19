from __future__ import annotations

from pathlib import Path

import pytest

from processor.cli import _transport
from processor.transports.bot_api import BOT_API_UPLOAD_LIMIT, BotApiTransport
from processor.transports.mtproto import MtprotoTransport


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


def test_bot_api_rejects_files_over_hosted_upload_limit(tmp_path: Path):
    path = tmp_path / "too-large.bin"
    with path.open("wb") as handle:
        handle.truncate(BOT_API_UPLOAD_LIMIT + 1)
    transport = BotApiTransport(token="test-token")
    with pytest.raises(ValueError, match="50,000,000 bytes"):
        transport.upload(path, chat_id=-100123, caption="fixture")
