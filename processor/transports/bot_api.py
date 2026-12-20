from __future__ import annotations

import os
from pathlib import Path

import requests

from processor.transports.base import StoredMessage

BOT_API_UPLOAD_LIMIT = 50_000_000  # Telegram hosted Bot API documents a 50 MB limit for non-photo uploads.


class BotApiTransport:
    name = "bot_api"

    def __init__(self, token: str | None = None, timeout: int = 180):
        self.token = token or os.environ["TELEGRAM_BOT_TOKEN"]
        self.timeout = timeout
        self.base = f"https://api.telegram.org/bot{self.token}"

    def upload(self, path: Path, *, chat_id: int, caption: str) -> StoredMessage:
        size = path.stat().st_size
        if size > BOT_API_UPLOAD_LIMIT:
            raise ValueError("Hosted Bot API upload limit is 50,000,000 bytes; select MTProto for larger files")
        try:
            with path.open("rb") as handle:
                response = requests.post(
                    f"{self.base}/sendDocument",
                    data={"chat_id": str(chat_id), "caption": caption[:1024]},
                    files={"document": (path.name, handle, "application/octet-stream")},
                    timeout=self.timeout,
                )
        except requests.RequestException:
            raise RuntimeError("Bot API upload network failure; request URL redacted") from None
        if response.status_code >= 400:
            raise RuntimeError(f"Bot API upload HTTP failure ({response.status_code}); request URL redacted")
        try:
            body = response.json()
        except ValueError:
            raise RuntimeError("Bot API upload returned invalid JSON; request URL redacted") from None
        if not body.get("ok"):
            raise RuntimeError(f"Bot API upload failed: {body.get('description', 'unknown error')}")
        message = body["result"]
        document = message.get("document") or {}
        reported = document.get("file_size")
        if reported is not None and int(reported) != size:
            raise RuntimeError(f"Bot API reported {reported} bytes, local file is {size} bytes")
        return StoredMessage("bot_api", int(message["chat"]["id"]), int(message["message_id"]), document.get("file_id"), reported or size)

    def delete(self, message: StoredMessage) -> None:
        try:
            response = requests.post(
                f"{self.base}/deleteMessage",
                json={"chat_id": message.chat_id, "message_id": message.message_id},
                timeout=30,
            )
        except requests.RequestException:
            raise RuntimeError("Bot API cleanup network failure; request URL redacted") from None
        if response.status_code >= 400:
            raise RuntimeError(f"Bot API cleanup HTTP failure ({response.status_code}); request URL redacted")
        try:
            body = response.json()
        except ValueError:
            raise RuntimeError("Bot API cleanup returned invalid JSON; request URL redacted") from None
        if not body.get("ok"):
            raise RuntimeError(f"Bot API cleanup failed: {body.get('description', 'unknown error')}")
