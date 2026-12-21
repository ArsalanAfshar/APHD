from __future__ import annotations

import asyncio
import os
from pathlib import Path

from telethon import TelegramClient, functions, types, utils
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

    def upload(
        self, path: Path, *, chat_id: int, caption: str, duration_seconds: int, width: int, height: int
    ) -> StoredMessage:
        async def run() -> StoredMessage:
            client = self._client()
            await client.connect()
            try:
                if not await client.is_user_authorized():
                    raise RuntimeError("MTProto session is not authorized; generate it interactively outside CI and store it as a secret")
                last_reported = -1
                def report_progress(current: int, total: int) -> None:
                    nonlocal last_reported
                    percent = int(current * 100 / total) if total else 0
                    if percent == 100 or percent // 5 > last_reported // 5:
                        last_reported = percent
                        print(f"stage=telegram_upload progress={percent}% uploaded_bytes={current} total_bytes={total}", flush=True)
                print(f"stage=telegram_upload_started bytes={path.stat().st_size}", flush=True)

                async def upload_as_spoiler_video():
                    uploaded_file = await client.upload_file(
                        str(path), file_size=path.stat().st_size, progress_callback=report_progress,
                    )
                    attributes, mime_type = utils.get_attributes(str(path), supports_streaming=True)
                    attributes = [item for item in attributes if not isinstance(item, types.DocumentAttributeVideo)]
                    attributes.append(types.DocumentAttributeVideo(
                        duration=float(duration_seconds), w=width, h=height, supports_streaming=True,
                    ))
                    media = types.InputMediaUploadedDocument(
                        file=uploaded_file, mime_type=mime_type, attributes=attributes,
                        force_file=False, spoiler=True,
                    )
                    entity = await client.get_input_entity(chat_id)
                    request = functions.messages.SendMediaRequest(entity, media, message=caption[:1024])
                    response = await client(request)
                    sent_message = client._get_response_message(request, response, entity)
                    if sent_message is None:
                        raise RuntimeError("Telegram upload completed without a message response")
                    return sent_message

                message = await asyncio.wait_for(
                    upload_as_spoiler_video(), timeout=float(os.environ.get("TELEGRAM_UPLOAD_TIMEOUT_SECONDS", "14400")),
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
