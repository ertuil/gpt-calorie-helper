import asyncio
from collections import defaultdict
import hashlib
import os
import time
from typing import Dict, Optional

from log import appLogger
from telethon import TelegramClient, events, errors, functions, types
from telethon.tl.custom.message import Message
from richtext import RichText
from database import is_whitelist



ADMIN_ID: int = int(os.environ.get("TELEGRAM_ADMIN_ID"))
TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_BOT_ID: int = int(TELEGRAM_BOT_TOKEN.split(":")[0])
TELEGRAM_API_ID = int(os.environ.get("TELEGRAM_API_ID"))
TELEGRAM_API_HASH = os.environ.get("TELEGRAM_API_HASH")

TELEGRAM_LENGTH_LIMIT = 4096
TELEGRAM_MIN_INTERVAL = 3

telegram_last_timestamp = defaultdict(lambda: None)
telegram_rate_limit_lock = defaultdict(asyncio.Lock)

bot = TelegramClient('bot', TELEGRAM_API_ID, TELEGRAM_API_HASH).start(bot_token=TELEGRAM_BOT_TOKEN)
# self_client = TelegramClient('self', TELEGRAM_API_ID, TELEGRAM_API_HASH).start(phone="+14132686451", password="3NyfPRjuMTcT62o6")

class PendingReplyManager:
    def __init__(self):
        self.messages: Dict[str, asyncio.Event] = {}

    def add(self, reply_id):
        assert reply_id not in self.messages
        self.messages[reply_id] = asyncio.Event()

    def remove(self, reply_id):
        if reply_id not in self.messages:
            return
        self.messages[reply_id].set()
        del self.messages[reply_id]

    async def wait_for(self, reply_id):
        if reply_id not in self.messages:
            return
        appLogger.info("PendingReplyManager waiting for %r", reply_id)
        await self.messages[reply_id].wait()
        appLogger.info("PendingReplyManager waiting for %r finished", reply_id)


pending_reply_manager = PendingReplyManager()


def within_interval(chat_id):
    global telegram_last_timestamp
    if telegram_last_timestamp[chat_id] is None:
        return False
    remaining_time = (
        telegram_last_timestamp[chat_id] + TELEGRAM_MIN_INTERVAL - time.time()
    )
    return remaining_time > 0


def ensure_interval(interval=TELEGRAM_MIN_INTERVAL):
    def decorator(func):
        async def new_func(*args, **kwargs):
            chat_id = args[0]
            async with telegram_rate_limit_lock[chat_id]:
                global telegram_last_timestamp
                if telegram_last_timestamp[chat_id] is not None:
                    remaining_time = (
                        telegram_last_timestamp[chat_id] + interval - time.time()
                    )
                    if remaining_time > 0:
                        await asyncio.sleep(remaining_time)
                result = await func(*args, **kwargs)
                telegram_last_timestamp[chat_id] = time.time()
                return result

        return new_func

    return decorator


def retry(max_retry=30, interval=10):
    def decorator(func):
        async def new_func(*args, **kwargs):
            for _ in range(max_retry - 1):
                try:
                    return await func(*args, **kwargs)
                except errors.FloodWaitError as e:
                    appLogger.exception(e)
                    await asyncio.sleep(interval)
            return await func(*args, **kwargs)

        return new_func

    return decorator


def only_admin(func):
    async def new_func(event: events.NewMessage.Event):
        message: Message = event.message
        if message.sender_id != ADMIN_ID:
            await send_message(
                message.chat_id, "Only admin can use this command", message.id
            )
            return
        await func(event)

    return new_func


def only_private(func):
    async def new_func(event):
        message: Message = event.message
        if message.chat_id != message.sender_id:
            await send_message(
                message.chat_id, "This command only works in private chat", message.id
            )
            return
        await func(event)

    return new_func


def only_whitelist(func):
    async def new_func(event):
        message: Message = event.message
        if not is_whitelist(message.chat_id):
            if message.chat_id == message.sender_id:
                await send_message(
                    message.chat_id, "This chat is not in whitelist", message.id
                )
            return
        await func(event)

    return new_func


def save_photo(photo_blob):  # TODO: change to async
    h = hashlib.sha256(photo_blob).hexdigest()
    dir = f"data/photos/{h[:2]}/{h[2:4]}"
    path = f"{dir}/{h}"
    if not os.path.isfile(path):
        os.makedirs(dir, exist_ok=True)
        with open(path, "wb") as f:
            f.write(photo_blob)
    return h


def load_photo(h):
    dir = f"data/photos/{h[:2]}/{h[2:4]}"
    path = f"{dir}/{h}"
    with open(path, "rb") as f:
        return f.read()


@retry()
@ensure_interval()
async def send_message(chat_id, text, reply_to_message_id, buttons: Optional[any] = None):
    appLogger.info('Sending message: chat_id=%r, reply_to_message_id=%r, text=%r', chat_id, reply_to_message_id, text)
    text = RichText(text)
    text, entities = text.to_telegram()
    msg = await bot.send_message(
        chat_id,
        text,
        reply_to=reply_to_message_id,
        link_preview=False,
        formatting_entities=entities,
        buttons=buttons,
    )
    appLogger.info('Message sent: chat_id=%r, reply_to_message_id=%r, message_id=%r', chat_id, reply_to_message_id, msg.id)
    return msg.id
    

@retry()
@ensure_interval()
async def edit_message(chat_id, text, message_id):
    appLogger.info('Editing message: chat_id=%r, message_id=%r, text=%r', chat_id, message_id, text)
    text = RichText(text)
    text, entities = text.to_telegram()
    try:
        await bot.edit_message(
            chat_id,
            message_id,
            text,
            link_preview=False,
            formatting_entities=entities,
        )
    except errors.MessageNotModifiedError as e:
        appLogger.info('Message not modified: chat_id=%r, message_id=%r', chat_id, message_id)
    else:
        appLogger.info('Message edited: chat_id=%r, message_id=%r', chat_id, message_id)

@retry()
@ensure_interval()
async def delete_message(chat_id, message_id):
    appLogger.info('Deleting message: chat_id=%r, message_id=%r', chat_id, message_id)
    await bot.delete_messages(
        chat_id,
        message_id,
    )
    appLogger.info('Message deleted: chat_id=%r, message_id=%r', chat_id, message_id)


class BotReplyMessages:
    def __init__(self, chat_id, orig_msg_id, prefix):
        self.prefix = prefix
        self.msg_len = TELEGRAM_LENGTH_LIMIT - len(prefix)
        assert self.msg_len > 0
        self.chat_id = chat_id
        self.orig_msg_id = orig_msg_id
        self.replied_msgs = []
        self.text = ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, type, value, tb):
        await self.finalize()
        for msg_id, _ in self.replied_msgs:
            pending_reply_manager.remove((self.chat_id, msg_id))

    async def _force_update(self, text):
        slices = []
        while len(text) > self.msg_len:
            slices.append(text[: self.msg_len])
            text = text[self.msg_len :]
        if text:
            slices.append(text)
        if not slices:
            slices = [""]  # deal with empty message

        for i in range(min(len(slices), len(self.replied_msgs))):
            msg_id, msg_text = self.replied_msgs[i]
            if slices[i] != msg_text:
                await edit_message(self.chat_id, self.prefix + slices[i], msg_id)
                self.replied_msgs[i] = (msg_id, slices[i])
        if len(slices) > len(self.replied_msgs):
            for i in range(len(self.replied_msgs), len(slices)):
                if i == 0:
                    reply_to = self.orig_msg_id
                else:
                    reply_to, _ = self.replied_msgs[i - 1]
                msg_id = await send_message(
                    self.chat_id, self.prefix + slices[i], reply_to
                )
                self.replied_msgs.append((msg_id, slices[i]))
                pending_reply_manager.add((self.chat_id, msg_id))
        if len(self.replied_msgs) > len(slices):
            for i in range(len(slices), len(self.replied_msgs)):
                msg_id, _ = self.replied_msgs[i]
                await delete_message(self.chat_id, msg_id)
                pending_reply_manager.remove((self.chat_id, msg_id))
            self.replied_msgs = self.replied_msgs[: len(slices)]

    async def update(self, text):
        self.text = text
        if not within_interval(self.chat_id):
            await self._force_update(self.text)

    async def finalize(self):
        await self._force_update(self.text)

