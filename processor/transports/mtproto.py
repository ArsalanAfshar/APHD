from __future__ import annotations

import asyncio
import os
from pathlib import Path

from telethon import TelegramClient, functions, helpers, types, utils
from telethon.sessions import StringSession

from processor.transports.base import StoredMessage


TELEGRAM_UPLOAD_PART_BYTES = 512 * 1024
TELEGRAM_UPLOAD_PARALLELISM_DEFAULT = 8
TELEGRAM_UPLOAD_PARALLELISM_MAX = 8


def _upload_parallelism() -> int:
    try:
        configured = int(os.environ.get("TELEGRAM_UPLOAD_PARTS_IN_FLIGHT", str(TELEGRAM_UPLOAD_PARALLELISM_DEFAULT)))
    except ValueError:
        configured = TELEGRAM_UPLOAD_PARALLELISM_DEFAULT
    return max(1, min(configured, TELEGRAM_UPLOAD_PARALLELISM_MAX))


async def _upload_file_parallel(client, path: Path, progress_callback=None):
    """Upload large files in bounded concurrent MTProto parts; preserve Telethon for small files."""
    file_size = path.stat().st_size
    if file_size <= 10 * 1024 * 1024:
        return await client.upload_file(
            str(path), file_size=file_size, progress_callback=progress_callback,
        )

    part_size = TELEGRAM_UPLOAD_PART_BYTES
    part_count = (file_size + part_size - 1) // part_size
    concurrency = _upload_parallelism()
    file_id = helpers.generate_random_long()
    sent = 0
    print(
        f"stage=telegram_upload_parts count={part_count} part_bytes={part_size} in_flight={concurrency}",
        flush=True,
    )

    async def send_part(index: int, payload: bytes) -> None:
        accepted = await client(functions.upload.SaveBigFilePartRequest(
            file_id, index, part_count, payload,
        ))
        if not accepted:
            raise RuntimeError(f"Telegram rejected upload part {index}")

    with path.open("rb") as source:
        next_index = 0
        while next_index < part_count:
            batch: list[tuple[int, bytes]] = []
            for _ in range(min(concurrency, part_count - next_index)):
                payload = source.read(part_size)
                if not payload:
                    raise RuntimeError(f"Unexpected EOF while reading upload part {next_index}")
                batch.append((next_index, payload))
                next_index += 1
            await asyncio.gather(*(send_part(index, payload) for index, payload in batch))
            sent += sum(len(payload) for _, payload in batch)
            if progress_callback:
                progress_callback(min(sent, file_size), file_size)

    return types.InputFileBig(file_id, part_count, path.name)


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
                    uploaded_file = await _upload_file_parallel(client, path, progress_callback=report_progress)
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

    def download_stored_video(self, chat_id: int, message_id: int, destination: Path) -> Path:
        async def run() -> Path:
            client = self._client()
            await client.connect()
            try:
                if not await client.is_user_authorized():
                    raise RuntimeError("MTProto session is not authorized")
                message = await client.get_messages(chat_id, ids=message_id)
                if message is None or not getattr(message, "media", None):
                    raise RuntimeError(f"Stored Telegram video {message_id} was not found")
                timeout = float(os.environ.get("TELEGRAM_ARCHIVE_DOWNLOAD_TIMEOUT_SECONDS", "1800"))
                downloaded = await asyncio.wait_for(
                    client.download_media(message, file=str(destination)), timeout=timeout,
                )
                path = Path(downloaded) if downloaded else destination
                if not path.is_file() or path.stat().st_size <= 0:
                    raise RuntimeError(f"Stored Telegram video {message_id} downloaded empty")
                return path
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
