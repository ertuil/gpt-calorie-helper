import base64
import copy
import datetime
import os
from typing import Optional

import httpx
from openai import AsyncOpenAI, OpenAI
import openai
from log import appLogger
from database import db
from telegram import load_photo

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")
OPENAI_BASE_URL = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
DEFAULT_MODEL = os.environ.get("DEFAULT_MODEL", "gpt-4-0125-preview")
GOOGLE_API_KEY = os.environ.get("GOOGLE_API_KEY")
GOOGLE_CSE_ID = os.environ.get("GOOGLE_CSE_ID")

GPT_OUTPUT_LIMIT = 4096
GPT_INPUT_LIMIT = 8000
PAGE_LIMIT = 1500

OPENAI_MAX_RETRY = 3
OPENAI_RETRY_INTERVAL = 10
FIRST_BATCH_DELAY = 1


aclient = openai.AsyncOpenAI(
    api_key=os.getenv("OPENAI_API_KEY"),
    max_retries=0,
    timeout=15,
)

def get_prompt(model):
    current_time = (datetime.datetime.utcnow() + datetime.timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')
    prompt = f"You are ChatGPT Telegram bot. ChatGPT is a large language model trained by OpenAI, based on the GPT-4 architecture. Answer as concisely as possible. Knowledge cutoff: Dec 2023. Current Beijing Time: {current_time}"
    return prompt

async def completion(chat_history, model, chat_id, msg_id, prompt: Optional[str]): # chat_history = [user, ai, user, ai, ..., user]
    if prompt is None:
        prompt = get_prompt(model)

    assert len(chat_history) % 2 == 1
    messages=[{"role": "system", "content": prompt}]
    roles = ["user", "assistant"]
    role_id = 0
    for msg in chat_history:
        messages.append({"role": roles[role_id], "content": msg})
        role_id = 1 - role_id
    appLogger.info('Request (chat_id=%r, msg_id=%r): %s', chat_id, msg_id, messages)
    stream = await aclient.chat.completions.create(model=model, messages=messages, stream=True)
    finished = False
    async for response in stream:
        # appLogger.info('Response (chat_id=%r, msg_id=%r): %s', chat_id, msg_id, response)
        assert not finished
        obj = response.choices[0]
        if obj.delta.role is not None:
            if obj.delta.role != 'assistant':
                raise ValueError("Role error")
        if obj.delta.content is not None:
            yield obj.delta.content
        if obj.finish_reason is not None or ('finish_details' in obj.model_extra and obj.finish_details is not None):
            appLogger.info(f"{obj.delta}")
            assert all(item is None or item == "" for item in [
                obj.delta.content,
                obj.delta.function_call,
                obj.delta.role,
                obj.delta.tool_calls,
            ])
            finish_reason = obj.finish_reason
            if 'finish_details' in obj.model_extra and obj.finish_details is not None:
                assert finish_reason is None
                finish_reason = obj.finish_details['type']
            if finish_reason == 'length':
                yield '\n\n[!] Error: Output truncated due to limit'
            elif finish_reason == 'stop':
                pass
            elif finish_reason is not None:
                if obj.finish_reason is not None:
                    yield f'\n\n[!] Error: finish_reason="{finish_reason}"'
                else:
                    yield f'\n\n[!] Error: finish_details="{obj.finish_details}"'
            finished = True

def construct_chat_history(chat_id, msg_id):
    messages = []
    should_be_bot = False
    model = DEFAULT_MODEL
    while True:
        key = repr((chat_id, msg_id))
        if key not in db:
            appLogger.error('History message not found (chat_id=%r, msg_id=%r)', chat_id, msg_id)
            return None, None
        is_bot, message, reply_id, *params = db[key]
        if params:
            model = params[0]
        if is_bot != should_be_bot:
            appLogger.error('Role does not match (chat_id=%r, msg_id=%r)', chat_id, msg_id)
            return None, None
        if isinstance(message, list):
            new_message = []
            for obj in message:
                if obj['type'] == 'text':
                    new_message.append(obj)
                else:
                    raise ValueError('Unknown message type in chat history')
            message = new_message
        messages.append(message)
        should_be_bot = not should_be_bot
        if reply_id is None:
            break
        msg_id = reply_id
    if len(messages) % 2 != 1:
        appLogger.error('First message not from user (chat_id=%r, msg_id=%r)', chat_id, msg_id)
        return None, None
    return messages[::-1], model
