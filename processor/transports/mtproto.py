from __future__ import annotations

import asyncio
import os
from pathlib import Path

from telethon import TelegramClient
from telethon.sessions import StringSession

from processor.transports.base import StoredMessage


class MtprotoTransport:
    """Dedicated-user-account transport. Session is read only from GitHub Actions secrets."""
    name = "mtproto"

    def __init__(self, api_id: int | None = None, api_hash: str | None = None, session: str | None = None):
        self.api_id = api_id or int(os.environ["TELEGRAM_API_ID"])
        self.api_hash = api_hash or os.environ["TELEGRAM_API_HASH"]
        self.session = session or os.environ["TELEGRAM_MT_SESSION"]

    def _client(self) -> TelegramClient:
        return TelegramClient(StringSession(self.session), self.api_id, self.api_hash, request_retries=3, connection_retries=3)

    def upload(self, path: Path, *, chat_id: int, caption: str) -> StoredMessage:
        async def run() -> StoredMessage:
            client = self._client()
            await client.connect()
            try:
                if not await client.is_user_authorized():
                    raise RuntimeError("MTProto session is not authorized; generate it interactively outside CI and store it as a secret")
                message = await client.send_file(
                    chat_id,
                    str(path),
                    caption=caption[:1024],
                    force_document=True,
                    part_size_kb=512,
                )
                if isinstance(message, list):
                    if len(message) != 1:
                        raise RuntimeError("Expected one stored message, received a media group")
                    message = message[0]
                document = getattr(message, "document", None)
                reported_size = int(document.size) if document and getattr(document, "size", None) else path.stat().st_size
                if reported_size != path.stat().st_size:
                    raise RuntimeError(f"MTProto reported {reported_size} bytes, local file is {path.stat().st_size} bytes")
                return StoredMessage("mtproto", int(message.chat_id), int(message.id), None, reported_size)
            finally:
                await client.disconnect()
        return asyncio.run(run())

    def delete(self, message: StoredMessage) -> None:
        async def run() -> None:
            client = self._client()
            await client.connect()
            try:
                if not await client.is_user_authorized():
                    raise RuntimeError("MTProto session is not authorized")
                await client.delete_messages(message.chat_id, [message.message_id])
            finally:
                await client.disconnect()
        asyncio.run(run())
