from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from processor import large_file_poc


def test_quick_large_file_poc_confirms_upload_copy_and_cleanup(tmp_path: Path, monkeypatch):
    size = 50_000_001
    file_path = tmp_path / "synthetic.bin"
    with file_path.open("wb") as stream:
        stream.seek(size - 1)
        stream.write(b"\0")
    monkeypatch.setenv("TELEGRAM_API_ID", "123")
    monkeypatch.setenv("TELEGRAM_API_HASH", "hash")
    monkeypatch.setenv("TELEGRAM_MT_SESSION", "session")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bot-token")
    cleanup: list[tuple[str, int]] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def connect(self):
            pass

        async def is_user_authorized(self):
            return True

        async def send_file(self, _chat, _path, **_kwargs):
            return SimpleNamespace(id=12, document=SimpleNamespace(size=size))

        async def delete_messages(self, chat_id, message_ids):
            cleanup.append(("archive", message_ids[0]))

        async def disconnect(self):
            pass

    monkeypatch.setattr(large_file_poc, "TelegramClient", FakeClient)
    monkeypatch.setattr(large_file_poc, "StringSession", lambda _session: object())
    calls: list[str] = []

    def fake_bot_api(method: str, payload: dict):
        calls.append(method)
        if method == "copyMessage":
            return {"message_id": 34, "document": {"file_size": size}}
        if method == "deleteMessage":
            return True
        raise AssertionError(method)

    monkeypatch.setattr(large_file_poc, "bot_api", fake_bot_api)
    result = asyncio.run(large_file_poc.upload_and_copy(file_path, -100123, 456, None, quick=True))

    assert result["ok"] is True
    assert result["mtproto_upload_confirmed"] is True
    assert result["bot_api_copy_confirmed"] is True
    assert result["sha256_checked"] is False
    assert calls == ["copyMessage", "deleteMessage"]
    assert cleanup == [("archive", 12)]
