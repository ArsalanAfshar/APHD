from __future__ import annotations

from pathlib import Path

import pytest

from processor.transports.bot_api import BOT_API_UPLOAD_LIMIT, BotApiTransport


def test_bot_api_rejects_files_over_hosted_upload_limit(tmp_path: Path):
    path = tmp_path / "too-large.bin"
    with path.open("wb") as handle:
        handle.truncate(BOT_API_UPLOAD_LIMIT + 1)
    transport = BotApiTransport(token="test-token")
    with pytest.raises(ValueError, match="50,000,000 bytes"):
        transport.upload(path, chat_id=-100123, caption="fixture")
