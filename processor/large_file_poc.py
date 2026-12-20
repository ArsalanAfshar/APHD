from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import requests
from telethon import TelegramClient
from telethon.sessions import StringSession


class PocFailure(RuntimeError):
    pass


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise PocFailure(f"Missing required environment variable: {name}")
    return value


def bot_api(method: str, payload: dict) -> dict:
    token = required("TELEGRAM_BOT_TOKEN")
    try:
        response = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=180)
    except requests.RequestException:
        raise PocFailure("Bot API network request failed; request URL redacted") from None
    if response.status_code >= 400:
        raise PocFailure(f"Bot API HTTP failure ({response.status_code}); request URL redacted")
    try:
        data = response.json()
    except ValueError:
        raise PocFailure("Bot API returned invalid JSON; request URL redacted") from None
    if not data.get("ok"):
        details = data.get("description", "unknown Telegram error")
        retry_after = (data.get("parameters") or {}).get("retry_after")
        raise PocFailure(f"Bot API {method} failed: {details}; retry_after={retry_after}")
    return data["result"]


async def upload_and_copy(path: Path, storage_chat: int, recipient_id: int, bot_username: str | None, *, quick: bool = False) -> dict:
    api_id = int(required("TELEGRAM_API_ID"))
    api_hash = required("TELEGRAM_API_HASH")
    upload_session = required("TELEGRAM_MT_SESSION")
    receiver = None
    if not quick:
        receive_session = required("TELEGRAM_TEST_RECEIVER_SESSION")
        receiver = TelegramClient(StringSession(receive_session), api_id, api_hash, request_retries=2)
    uploader = TelegramClient(StringSession(upload_session), api_id, api_hash, request_retries=2)
    await uploader.connect()
    if receiver is not None:
        await receiver.connect()
    source_message = None
    bot_message_id = None
    bot_message_deleted = False
    started = time.monotonic()
    try:
        if not await uploader.is_user_authorized():
            raise PocFailure("Uploader MTProto session is not authorized")
        if receiver is not None and not await receiver.is_user_authorized():
            raise PocFailure("Recipient MTProto session is not authorized")
        source_message = await uploader.send_file(storage_chat, str(path), force_document=True, caption="Authorized large-file transport proof of concept", part_size_kb=512)
        if isinstance(source_message, list):
            if len(source_message) != 1:
                raise PocFailure("Expected one storage message")
            source_message = source_message[0]
        if not source_message.document or int(source_message.document.size) != path.stat().st_size:
            raise PocFailure("MTProto storage upload size check failed")
        copied = bot_api("copyMessage", {
            "chat_id": recipient_id,
            "from_chat_id": storage_chat,
            "message_id": int(source_message.id),
        })
        bot_message_id = int(copied["message_id"])
        copied_size = None
        for key in ("document", "video", "audio"):
            if copied.get(key) and copied[key].get("file_size") is not None:
                copied_size = int(copied[key]["file_size"])
                break
        if copied_size is not None and copied_size != path.stat().st_size:
            raise PocFailure(f"Bot API copy reports {copied_size} bytes; source is {path.stat().st_size}")
        if quick:
            if not any(copied.get(key) for key in ("document", "video", "audio")):
                raise PocFailure("Bot API copy returned no media attachment")
            wait_seconds = int(os.environ.get("POC_DELETE_AFTER_SECONDS", "0"))
            if wait_seconds > 0:
                time.sleep(wait_seconds)
            deleted = bot_api("deleteMessage", {"chat_id": recipient_id, "message_id": bot_message_id})
            if deleted is not True:
                raise PocFailure("Bot API did not confirm the recipient message deletion")
            bot_message_deleted = True
            return {
                "ok": True, "mode": "quick", "size_bytes": path.stat().st_size,
                "mtproto_upload_confirmed": True, "bot_api_copy_confirmed": True,
                "copy_reported_size": copied_size, "sha256_checked": False,
                "recipient_message_deleted": True, "elapsed_seconds": round(time.monotonic() - started, 1),
            }
        if receiver is None or not bot_username:
            raise PocFailure("Full verification requires TELEGRAM_TEST_RECEIVER_SESSION and TELEGRAM_BOT_USERNAME")
        bot_entity = await receiver.get_entity(bot_username)
        delivered = await receiver.get_messages(bot_entity, ids=bot_message_id)
        if not delivered or not getattr(delivered, "document", None):
            raise PocFailure("Recipient MTProto client could not read the copied document")
        if int(delivered.document.size) != path.stat().st_size:
            raise PocFailure(f"Recipient sees {delivered.document.size} bytes; expected {path.stat().st_size}")
        temp = path.with_name(path.name + ".receiver-check")
        try:
            downloaded = await receiver.download_media(delivered, file=str(temp))
            if not downloaded or not temp.exists():
                raise PocFailure("Recipient MTProto client could not download the copied media")
            source_hash = sha256(path)
            receiver_hash = sha256(temp)
            if source_hash != receiver_hash:
                raise PocFailure(f"SHA-256 mismatch: source={source_hash}, recipient={receiver_hash}")
        finally:
            temp.unlink(missing_ok=True)
        wait_seconds = int(os.environ.get("POC_DELETE_AFTER_SECONDS", "20"))
        if wait_seconds > 0:
            time.sleep(wait_seconds)
        deleted = bot_api("deleteMessage", {"chat_id": recipient_id, "message_id": bot_message_id})
        if deleted is not True:
            raise PocFailure("Bot API did not confirm the recipient message deletion")
        bot_message_deleted = True
        return {
            "ok": True,
            "mode": "full",
            "size_bytes": path.stat().st_size,
            "sha256": source_hash,
            "copied_message_id": bot_message_id,
            "sha256_match": True,
            "delete_confirmed": True,
            "elapsed_seconds": round(time.monotonic() - started, 1),
        }
    finally:
        if bot_message_id is not None and not bot_message_deleted:
            try:
                bot_api("deleteMessage", {"chat_id": recipient_id, "message_id": bot_message_id})
            except Exception as error:
                print(f"warning: recipient cleanup failed ({type(error).__name__})", file=sys.stderr)
        if source_message is not None:
            try:
                await uploader.delete_messages(storage_chat, [int(source_message.id)])
            except Exception as error:
                print(f"warning: storage cleanup failed ({type(error).__name__})", file=sys.stderr)
        if receiver is not None:
            await receiver.disconnect()
        await uploader.disconnect()


def main() -> int:
    parser = argparse.ArgumentParser(description="Test MTProto upload and Bot API copy for a synthetic file larger than 50 MB")
    parser.add_argument("file", type=Path, help="Synthetic test file larger than 50 MB")
    parser.add_argument("--quick", action="store_true", help="Skip receiver download/checksum; confirm upload and copy, then clean up")
    args = parser.parse_args()
    path = args.file.resolve()
    if not path.is_file():
        parser.error("file does not exist")
    if path.stat().st_size <= 50_000_000:
        parser.error("POC file must be larger than the hosted Bot API direct-upload limit (50,000,000 bytes)")
    try:
        storage_chat = int(required("STORAGE_CHANNEL_ID"))
        recipient_id = int(required("TELEGRAM_TEST_RECIPIENT_ID"))
        bot_username = None if args.quick else required("TELEGRAM_BOT_USERNAME").lstrip("@")
        result = asyncio.run(upload_and_copy(path, storage_chat, recipient_id, bot_username, quick=args.quick))
    except Exception as error:
        print(json.dumps({"ok": False, "error_type": type(error).__name__, "error": str(error)}), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
