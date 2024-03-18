import os
from telethon import TelegramClient

TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_BOT_ID: int = int(TELEGRAM_BOT_TOKEN.split(":")[0])
TELEGRAM_API_ID = int(os.environ.get("TELEGRAM_API_ID"))
TELEGRAM_API_HASH = os.environ.get("TELEGRAM_API_HASH")

TELEGRAM_USER_PHONE = os.environ.get("TELEGRAM_USER_PHONE")
TELEGRAM_USER_PASSWORD = os.environ.get("TELEGRAM_USER_PASSWORD")

self_client = TelegramClient("self", TELEGRAM_API_ID, TELEGRAM_API_HASH).start(
    phone=TELEGRAM_USER_PHONE, password=TELEGRAM_USER_PASSWORD
)


async def main():
    me = await self_client.get_me()
    print(me.stringify())

    await self_client.send_message(TELEGRAM_BOT_ID, "/report")


if __name__ == "__main__":
    with self_client:
        self_client.loop.run_until_complete(main())
