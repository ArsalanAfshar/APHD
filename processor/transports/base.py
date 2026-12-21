from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class StoredMessage:
    transport: str
    chat_id: int
    message_id: int
    file_id: str | None = None
    reported_size: int | None = None


class TelegramUploadTransport(Protocol):
    name: str

    def upload(
        self, path: Path, *, chat_id: int, caption: str, duration_seconds: int, width: int, height: int
    ) -> StoredMessage: ...

    def delete(self, message: StoredMessage) -> None: ...
