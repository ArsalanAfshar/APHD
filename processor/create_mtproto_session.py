from __future__ import annotations

import asyncio
import getpass
import os

from telethon import TelegramClient
from telethon.sessions import StringSession


async def main() -> None:
    api_id = int(os.environ.get("TELEGRAM_API_ID") or input("Telegram API ID: ").strip())
    api_hash = os.environ.get("TELEGRAM_API_HASH") or getpass.getpass("Telegram API hash: ")
    client = TelegramClient(StringSession(), api_id, api_hash)
    await client.start()
    try:
        print("\nStore this session string as a protected GitHub Environment secret. Do not commit it or send it in chat:\n")
        print(client.session.save())
        print("\nSession generated. Close this terminal and clear clipboard/history after saving it securely.")
    finally:
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
