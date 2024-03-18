import asyncio
import time
import traceback

import openai

from database import (
    db,
    add_whitelist,
    del_whitelist,
    get_whitelist,
    is_whitelist,
)
from log import setup_logging, appLogger
from richtext import RichText
from telegram import (
    BotReplyMessages,
    bot,
    pending_reply_manager,
    save_photo,
    send_message,
    only_admin,
    only_private,
    only_whitelist,
    TELEGRAM_BOT_ID,
)
from telethon import events, types, functions
from telethon.tl.custom.message import Message
from gpt import (
    FIRST_BATCH_DELAY,
    GPT_INPUT_LIMIT,
    OPENAI_MAX_RETRY,
    OPENAI_RETRY_INTERVAL,
    completion,
    construct_chat_history,
    DEFAULT_MODEL,
)


@bot.on(events.NewMessage(pattern=r"/ping"))
async def ping_handler(event: events.NewMessage.Event):
    message: Message = event.message
    await send_message(
        message.chat_id,
        f"chat_id={message.chat_id} user_id={message.sender_id} is_whitelisted={is_whitelist(message.chat_id)}",
        message.id,
    )
    raise events.StopPropagation


@bot.on(events.NewMessage(pattern=r"/add_whitelist\s*\-?\d*"))
@only_admin
async def add_whitelist_handler(event: events.NewMessage.Event):
    message: Message = event.message
    new_id = message.chat_id
    raw_msg = message.raw_text
    try:
        raw_msg = raw_msg.replace("/add_whitelist", "")
        new_id = int(raw_msg.strip())
    except:
        pass
    if is_whitelist(new_id):
        await send_message(message.chat_id, "Already in whitelist", message.id)
        raise events.StopPropagation

    add_whitelist(new_id)
    await send_message(message.chat_id, "Whitelist added", message.id)
    raise events.StopPropagation


@bot.on(events.NewMessage(pattern=r"/del_whitelist\s*\-?\d*"))
@only_admin
async def del_whitelist_handler(event: events.NewMessage.Event):
    message: Message = event.message
    new_id = message.chat_id
    raw_msg = message.raw_text
    try:
        raw_msg = raw_msg.replace("/del_whitelist", "")
        new_id = int(raw_msg.strip())
    except:
        pass

    if not is_whitelist(new_id):
        await send_message(message.chat_id, "Not in whitelist", message.id)
        raise events.StopPropagation

    del_whitelist(new_id)
    await send_message(message.chat_id, "Whitelist deleted", message.id)
    raise events.StopPropagation


@bot.on(events.NewMessage(pattern=r"/get_whitelist"))
@only_admin
@only_private
async def get_whitelist_handler(event: events.NewMessage.Event):
    message: Message = event.message
    await send_message(message.chat_id, str(get_whitelist()), message.id)
    raise events.StopPropagation


@bot.on(events.NewMessage)
@only_whitelist
async def reply_handler(event: events.NewMessage.Event):
    message: Message = event.message
    chat_id = message.chat_id
    sender_id = message.sender_id
    msg_id = message.id
    text = message.message
    appLogger.info(
        "New message: chat_id=%r, sender_id=%r, msg_id=%r, text=%r, photo=%s, document=%s",
        chat_id,
        sender_id,
        msg_id,
        text,
        message.photo,
        message.document,
    )
    reply_to_id = None
    model = DEFAULT_MODEL
    extra_photo_message = None
    extra_document_message = None
    if (
        not text and message.photo is None and message.document is None
    ):  # unknown media types
        return
    if message.is_reply:
        reply_to_message = await message.get_reply_message()
        if reply_to_message.sender_id == TELEGRAM_BOT_ID:  # user reply to bot message
            reply_to_id = message.reply_to.reply_to_msg_id
            await pending_reply_manager.wait_for((chat_id, reply_to_id))
        elif reply_to_message.photo is not None:  # user reply to a photo
            extra_photo_message = reply_to_message
        elif reply_to_message.document is not None:  # user reply to a document
            extra_document_message = reply_to_message
        else:
            return
    if (
        not message.is_reply
        or extra_photo_message is not None
        or extra_document_message is not None
    ):  # new message
        if text.startswith("!"):
            text = text[len(m["prefix"]) :]
            model = DEFAULT_MODEL
        else:  # not reply or new message to bot
            if chat_id == sender_id:  # if in private chat, send hint
                await send_message(
                    chat_id,
                    "Please start a new conversation with $ or reply to a bot message",
                    msg_id,
                )
            return

    photo_message = message if message.photo is not None else extra_photo_message
    photo_hash = None
    if photo_message is not None:
        if photo_message.grouped_id is not None:
            await send_message(
                chat_id,
                "Grouped photos are not yet supported, but will be supported soon",
                msg_id,
            )
            return
        photo_blob = await photo_message.download_media(bytes)
        photo_hash = save_photo(photo_blob)

    document_message = (
        message if message.document is not None else extra_document_message
    )
    document_text = None
    if document_message is not None:
        if document_message.grouped_id is not None:
            await send_message(
                chat_id,
                "Grouped files are not yet supported, but will be supported soon",
                msg_id,
            )
            return
        if document_message.document.size > GPT_INPUT_LIMIT:
            await send_message(chat_id, "File too large", msg_id)
            return
        document_blob = await document_message.download_media(bytes)
        try:
            document_text = document_blob.decode()
            assert all(c != "\x00" for c in document_text)
        except:
            await send_message(
                chat_id, "File is not text file or not valid UTF-8", msg_id
            )
            return

    if photo_hash:
        new_message = [
            {"type": "text", "text": text},
            {"type": "image", "hash": photo_hash},
        ]
    elif document_text:
        if text:
            new_message = document_text + "\n\n" + text
        else:
            new_message = document_text
    else:
        new_message = text

    db[repr((chat_id, msg_id))] = (False, new_message, reply_to_id, model)

    chat_history, model = construct_chat_history(chat_id, msg_id)
    if chat_history is None:
        await send_message(
            chat_id,
            f"[!] Error: Unable to proceed with this conversation. Potential causes: the message replied to may be incomplete, contain an error, be a system message, or not exist in the database.",
            msg_id,
        )
        return

    error_cnt = 0
    while True:
        reply = ""
        async with BotReplyMessages(chat_id, msg_id, f"[{model}] ") as replymsgs:
            try:
                stream = completion(chat_history, model, chat_id, msg_id)
                first_update_timestamp = None
                async for delta in stream:
                    reply += delta
                    if first_update_timestamp is None:
                        first_update_timestamp = time.time()
                    if time.time() >= first_update_timestamp + FIRST_BATCH_DELAY:
                        await replymsgs.update(
                            RichText.from_markdown(reply) + " [!Generating...]"
                        )
                await replymsgs.update(RichText.from_markdown(reply))
                await replymsgs.finalize()
                for message_id, _ in replymsgs.replied_msgs:
                    db[repr((chat_id, message_id))] = (True, reply, msg_id, model)
                return
            except Exception as e:
                error_cnt += 1
                appLogger.exception(
                    "Error (chat_id=%r, msg_id=%r, cnt=%r): %s",
                    chat_id,
                    msg_id,
                    error_cnt,
                    e,
                )
                will_retry = (
                    not isinstance(e, openai.BadRequestError)
                    and error_cnt <= OPENAI_MAX_RETRY
                )
                error_msg = (
                    f"[!] Error: {traceback.format_exception_only(e)[-1].strip()}"
                )
                if will_retry:
                    error_msg += f"\nRetrying ({error_cnt}/{OPENAI_MAX_RETRY})..."
                if reply:
                    error_msg = reply + "\n\n" + error_msg
                await replymsgs.update(error_msg)
                if will_retry:
                    await asyncio.sleep(OPENAI_RETRY_INTERVAL)
                if not will_retry:
                    break


async def main():
    async with bot:

        assert await bot(
            functions.bots.SetBotCommandsRequest(
                scope=types.BotCommandScopeDefault(),
                lang_code="en",
                commands=[
                    types.BotCommand(command, description)
                    for command, description in [
                        ("ping", "Test bot connectivity"),
                        ("add_whitelist", "Add chat to whitelist"),
                        ("del_whitelist", "Delete chat from whitelist"),
                        ("get_whitelist", "Get whitelist"),
                    ]
                ],
            )
        )
        await bot.run_until_disconnected()


if __name__ == "__main__":
    print(db, db["whitelist"])
    loop = asyncio.get_event_loop()
    loop.run_until_complete(main())
