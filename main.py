import asyncio
import time
import traceback

import openai

from database import (
    add_daily_history,
    add_plan,
    db,
    add_whitelist,
    del_whitelist,
    get_daily_history,
    get_plan,
    get_whitelist,
    is_whitelist,
    reset_daily_history,
    reset_daily_history_all,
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
from telethon import Button, events, types, functions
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


@bot.on(events.NewMessage(pattern=r"/set_plan"))
@only_whitelist
async def set_plan_handler(event: events.NewMessage.Event):
    message: Message = event.message
    chat_id = message.chat_id
    sender_id = message.sender_id
    msg_id = message.id
    reply_to_id = None
    text = message.message
    appLogger.info(
        "Set Plan: chat_id=%r, sender_id=%r, msg_id=%r, text=%r, photo=%s, document=%s",
        chat_id,
        sender_id,
        msg_id,
        text,
        message.photo,
        message.document,
    )

    if text.startswith("/set_plan"):
        text = text.replace("/set_plan", "").strip()

    if len(text) == 0:
        help_msg = """请输入你的性别、年龄、身高、体重、目标时间（天）、目标体重、平均日静息能量（千卡）、当前日均活动能量（千卡）和其他要求，以空格分隔。
例如：男 25 180 90 365 75 1900 300
"""
        await send_message(message.chat_id, help_msg, message.id)
        raise events.StopPropagation

    info_list = text.split(" ")
    if len(info_list) < 8:
        help_msg = "输入的信息不完整，请重新输入。"
        await send_message(message.chat_id, help_msg, message.id)
        raise events.StopPropagation

    personal_sex = info_list[0]
    personal_age = info_list[1]
    personal_height = info_list[2]
    personal_weight = info_list[3]
    personal_target_days = info_list[4]
    personal_target_weight = info_list[5]
    personal_rest_energy = info_list[6]
    personal_activity_energy = info_list[7]

    if len(info_list) > 8:
        personal_other_requirements = " ".join(info_list[8:])
    else:
        personal_other_requirements = ""

    personal_info = f"""个人信息：
    性别：{personal_sex}
    年龄：{personal_age}
    身高：{personal_height}
    体重：{personal_weight}
    减肥目标时间：{personal_target_days}
    减肥目标体重：{personal_target_weight}
    当前平均日静息能量：{personal_rest_energy} 千卡
    当前日均活动能量：{personal_activity_energy} 千卡
    其他要求：{personal_other_requirements}
"""

    prompt = f"现在你是健康管理专家。请你为下面的用户指定减肥计划，具体包括：用户的基本信息；每日能量赤字；每日摄入的热量；早餐、中餐、晚餐、零食的摄入热量推荐值、推荐的运动量和运动时间、其他建议。热量单位使用千卡。请直接给出减肥计划。"
    new_message = personal_info

    db[repr((chat_id, msg_id))] = (False, new_message, reply_to_id, DEFAULT_MODEL)

    chat_history = [new_message]

    error_cnt = 0
    while True:
        reply = ""
        async with BotReplyMessages(
            chat_id, msg_id, f"[{DEFAULT_MODEL}] "
        ) as replymsgs:
            try:
                stream = completion(
                    chat_history, DEFAULT_MODEL, chat_id, msg_id, prompt
                )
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
                    db[repr((chat_id, message_id))] = (
                        True,
                        reply,
                        msg_id,
                        DEFAULT_MODEL,
                    )

                ## save plan
                appLogger.info("Saving plan for chat_id=%r content=%r", chat_id, reply)
                add_plan(sender_id, reply)
                reset_daily_history_all(sender_id)
                break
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

    raise events.StopPropagation


@bot.on(events.NewMessage(pattern=r"/get_plan"))
@only_whitelist
async def get_plan_handler(event: events.NewMessage.Event):
    message: Message = event.message
    chat_id = message.chat_id
    sender_id = message.sender_id
    msg_id = message.id
    reply_to_id = None
    text = message.message
    appLogger.info(
        "Get Plan: chat_id=%r, sender_id=%r, msg_id=%r, text=%r, photo=%s, document=%s",
        chat_id,
        sender_id,
        msg_id,
        text,
        message.photo,
        message.document,
    )

    self_plan = get_plan(sender_id)
    if self_plan is None:
        help_msg = "请先设置你的减肥计划。(/set_plan)"
        await send_message(message.chat_id, help_msg, message.id)
        raise events.StopPropagation

    await send_message(message.chat_id, self_plan, message.id)

    raise events.StopPropagation


@bot.on(events.NewMessage(pattern=r"^[早中午晚夜运动锻炼水果零食].*"))
@only_whitelist
async def daily_record_handler(event: events.NewMessage.Event):
    message: Message = event.message
    chat_id = message.chat_id
    sender_id = message.sender_id
    msg_id = message.id
    reply_to_id = None
    text = message.message
    appLogger.info(
        "Daily Record: chat_id=%r, sender_id=%r, msg_id=%r, text=%r, photo=%s, document=%s",
        chat_id,
        sender_id,
        msg_id,
        text,
        message.photo,
        message.document,
    )

    self_plan = get_plan(sender_id)
    if self_plan is None:
        help_msg = "请先设置你的减肥计划。(/set_plan)"
        await send_message(message.chat_id, help_msg, message.id)
        raise events.StopPropagation

    if "-q" in text:
        text = text.replace("-q", "").strip()
        add_daily_history(sender_id, [text, text])
        await send_message(message.chat_id, "记录成功", message.id, )
        raise events.StopPropagation

    prompt = f"""现在你是健康管理专家。你为用户指定的减肥计划是
{self_plan}

请你根据用户输入，估算用户的饮食摄入或运动消耗的热量，并判断是否符合减肥计划。热量单位使用千卡。请直接给出评估结果。
"""

    new_message = text

    db[repr((chat_id, msg_id))] = (False, new_message, reply_to_id, DEFAULT_MODEL)

    chat_history = [new_message]

    error_cnt = 0
    while True:
        reply = ""
        async with BotReplyMessages(
            chat_id, msg_id, f"[{DEFAULT_MODEL}] "
        ) as replymsgs:
            try:
                stream = completion(
                    chat_history, DEFAULT_MODEL, chat_id, msg_id, prompt
                )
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
                    db[repr((chat_id, message_id))] = (
                        True,
                        reply,
                        msg_id,
                        DEFAULT_MODEL,
                    )

                ## save daily record
                appLogger.info(
                    "Saving daily record for chat_id=%r content=%r suggestion=%r",
                    chat_id,
                    new_message,
                    reply,
                )
                add_daily_history(sender_id, [new_message, reply])
                break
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

    raise events.StopPropagation


@bot.on(events.NewMessage(pattern=r"/get_daily_meal"))
@only_whitelist
async def get_daily_meal_handler(event: events.NewMessage.Event):
    message: Message = event.message
    chat_id = message.chat_id
    sender_id = message.sender_id
    msg_id = message.id
    text = message.message
    appLogger.info(
        "Get Daily Meal: chat_id=%r, sender_id=%r, msg_id=%r, text=%r, photo=%s, document=%s",
        chat_id,
        sender_id,
        msg_id,
        text,
        message.photo,
        message.document,
    )

    daily_history = get_daily_history(sender_id)
    if daily_history is None or len(daily_history) == 0:
        help_msg = "没有找到你的每日记录。"
        await send_message(message.chat_id, help_msg, message.id)
        raise events.StopPropagation
    
    input_list = daily_history[::2]
    output_msg = "\n".join(input_list)
    output_msg = "您的每日记录：\n" + output_msg
    await send_message(message.chat_id, output_msg, message.id)
    raise events.StopPropagation


@bot.on(events.NewMessage(pattern=r"/del_daily_meal"))
@only_whitelist
async def del_daily_meal_handler(event: events.NewMessage.Event):
    message: Message = event.message
    chat_id = message.chat_id
    sender_id = message.sender_id
    msg_id = message.id
    text = message.message
    appLogger.info(
        "Get Daily Meal: chat_id=%r, sender_id=%r, msg_id=%r, text=%r, photo=%s, document=%s",
        chat_id,
        sender_id,
        msg_id,
        text,
        message.photo,
        message.document,
    )

    daily_history = get_daily_history(sender_id)
    if daily_history is None or len(daily_history) == 0:
        help_msg = "没有找到你的每日记录。"
        await send_message(message.chat_id, help_msg, message.id)
        raise events.StopPropagation
    
    lx = len(daily_history)
    if lx % 2 != 0:
        new_lx = lx - 2
    else:
        new_lx = lx - 1

    new_msgs = daily_history[:new_lx].copy()

    try:
        reset_daily_history(sender_id)
        add_daily_history(sender_id, new_msgs)

        input_list = new_msgs[::2]
        output_msg = "\n".join(input_list)
        output_msg = "【更新】您的每日记录为：\n" + output_msg
        await send_message(message.chat_id, output_msg, message.id)
    except:
        help_msg = "删除每日记录失败"
        await send_message(message.chat_id, help_msg, message.id)
    raise events.StopPropagation


@bot.on(events.NewMessage(pattern=r"/reset_daily_history"))
@only_whitelist
async def reset_daily_handler(event: events.NewMessage.Event):
    message: Message = event.message
    chat_id = message.chat_id
    sender_id = message.sender_id
    msg_id = message.id
    text = message.message
    appLogger.info(
        "Reset daily information handler: chat_id=%r, sender_id=%r, msg_id=%r, text=%r, photo=%s, document=%s",
        chat_id,
        sender_id,
        msg_id,
        text,
        message.photo,
        message.document,
    )

    try:
        reset_daily_history(sender_id)
    except:
        help_msg = "reset daily information failed"
        await send_message(message.chat_id, help_msg, message.id)

    help_msg = "reset daily information successful"
    await send_message(message.chat_id, help_msg, message.id)

    raise events.StopPropagation


@bot.on(events.NewMessage(pattern=r"/reset_daily_history_all"))
@only_whitelist
async def reset_all_handler(event: events.NewMessage.Event):
    message: Message = event.message
    chat_id = message.chat_id
    sender_id = message.sender_id
    msg_id = message.id
    text = message.message
    appLogger.info(
        "Reset daily information handler: chat_id=%r, sender_id=%r, msg_id=%r, text=%r, photo=%s, document=%s",
        chat_id,
        sender_id,
        msg_id,
        text,
        message.photo,
        message.document,
    )

    try:
        reset_daily_history_all(sender_id)
    except:
        help_msg = "reset all daily information failed"
        await send_message(message.chat_id, help_msg, message.id)

    help_msg = "reset all daily information successful"
    await send_message(message.chat_id, help_msg, message.id)

    raise events.StopPropagation


@bot.on(events.NewMessage(pattern=r"/report"))
@only_whitelist
async def daily_report_handler(event: events.NewMessage.Event):
    message: Message = event.message
    chat_id = message.chat_id
    sender_id = message.sender_id
    msg_id = message.id
    reply_to_id = None
    text = message.message
    appLogger.info(
        "Daily Report Handler: chat_id=%r, sender_id=%r, msg_id=%r, text=%r, photo=%s, document=%s",
        chat_id,
        sender_id,
        msg_id,
        text,
        message.photo,
        message.document,
    )

    self_plan = get_plan(sender_id)
    if self_plan is None:
        help_msg = "请先设置你的减肥计划。(/set_plan)"
        await send_message(message.chat_id, help_msg, message.id)
        raise events.StopPropagation

    daily_history = get_daily_history(sender_id)
    if daily_history is None or len(daily_history) == 0:
        help_msg = "没有找到你的每日记录。"
        await send_message(message.chat_id, help_msg, message.id)
        raise events.StopPropagation

    input_list = daily_history[::2]
    # suggest_list = daily_history[1::2]
    # msg_list = []
    # max_pair = min(len(input_list), len(suggest_list))
    # for idx in range(max_pair):
    #     i = input_list[idx]
    #     s = suggest_list[idx]
    #     s = s.replace("\n", "\t")
    #     msg = f"情况： {i} \t 意见：{s}"
    #     msg_list.append(msg)

    test_query = "\n".join(input_list)

    prompt = f"""现在你是健康管理专家。你为用户指定的减肥计划是
{self_plan}

请你评估用户输入的全天饮食或运动状况：将用户今日三餐、运动的热量和计划对比；计算全天总摄入热量和总消耗热量（静息热量+活动热量）；评估今天是否符合减肥计划；可以给出若干具体的建议。热量单位使用千卡。请直接给出评估结果。
"""

    new_message = test_query

    db[repr((chat_id, msg_id))] = (False, new_message, reply_to_id, DEFAULT_MODEL)

    chat_history = [new_message]

    error_cnt = 0
    while True:
        reply = ""
        async with BotReplyMessages(
            chat_id, msg_id, f"[{DEFAULT_MODEL}] "
        ) as replymsgs:
            try:
                stream = completion(
                    chat_history, DEFAULT_MODEL, chat_id, msg_id, prompt
                )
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
                    db[repr((chat_id, message_id))] = (
                        True,
                        reply,
                        msg_id,
                        DEFAULT_MODEL,
                    )
                break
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

    raise events.StopPropagation


@bot.on(events.NewMessage(pattern=r"/search"))
@only_whitelist
async def search_handler(event: events.NewMessage.Event):
    message: Message = event.message
    chat_id = message.chat_id
    sender_id = message.sender_id
    msg_id = message.id
    reply_to_id = None
    text = message.message
    appLogger.info(
        "Set Plan: chat_id=%r, sender_id=%r, msg_id=%r, text=%r, photo=%s, document=%s",
        chat_id,
        sender_id,
        msg_id,
        text,
        message.photo,
        message.document,
    )

    if text.startswith("/search"):
        text = text.replace("/search", "").strip()

    if len(text) == 0:
        help_msg = """请输入谷歌搜索关键词
"""
        await send_message(message.chat_id, help_msg, message.id)
        raise events.StopPropagation

    new_message = text

    db[repr((chat_id, msg_id))] = (False, new_message, reply_to_id, DEFAULT_MODEL)

    chat_history = [new_message]

    error_cnt = 0
    while True:
        reply = ""
        async with BotReplyMessages(
            chat_id, msg_id, f"[{DEFAULT_MODEL}] "
        ) as replymsgs:
            try:
                stream = completion(
                    chat_history,
                    DEFAULT_MODEL,
                    chat_id,
                    msg_id,
                    prompt=None,
                    search=True,
                )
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
                    db[repr((chat_id, message_id))] = (
                        True,
                        reply,
                        msg_id,
                        DEFAULT_MODEL,
                    )

                break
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
    if not text:
        return
    if message.is_reply:
        reply_to_message = await message.get_reply_message()
        if reply_to_message.sender_id == TELEGRAM_BOT_ID:  # user reply to bot message
            reply_to_id = message.reply_to.reply_to_msg_id
            await pending_reply_manager.wait_for((chat_id, reply_to_id))
        else:
            return
    if not message.is_reply:  # new message
        if chat_id == sender_id:  # if in private chat, send hint
            await send_message(
                chat_id,
                "请使用关键词 早饭、中饭、午饭、晚饭、运动、水果、零食等，触发记录每日饮食或运动",
                msg_id,
            )
        raise events.StopPropagation

    new_message = text

    db[repr((chat_id, msg_id))] = (False, new_message, reply_to_id, DEFAULT_MODEL)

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


@bot.on(events.CallbackQuery())
async def callback(event: events.CallbackQuery.Event):
    pass


async def main():

    async with bot:

        assert await bot(
            functions.bots.SetBotCommandsRequest(
                scope=types.BotCommandScopeDefault(),
                lang_code="en",
                commands=[
                    types.BotCommand(command, description)
                    for command, description in [
                        ("ping", "测试Bot连通性"),
                        ("report", "报告每日饮食和运动情况（日报）"),
                        ("get_daily_meal", "获取你的今日进食/运动记录"),
                        ("del_daily_meal", "删除你的最近一条今日进食/运动记录"),
                        (
                            "search",
                            "使用谷歌搜索饮食热量",
                        ),
                        ("set_plan", "设置个人减肥计划"),
                        ("get_plan", "获取个人减肥计划"),
                        ("add_whitelist", "添加用户/组到白名单 (管理员)"),
                        ("del_whitelist", "删除用户/组到白名单 (管理员)"),
                        ("get_whitelist", "获取白名单 (管理员)"),
                        ("reset_daily_history", "重置你的每日记录（谨慎）"),
                        ("reset_daily_history_all", "重置所有用户的每日记录（谨慎）"),
                    ]
                ],
            )
        )
        await bot.run_until_disconnected()
        db.close()


if __name__ == "__main__":
    print(db, db["whitelist"])
    loop = asyncio.get_event_loop()
    loop.run_until_complete(main())
