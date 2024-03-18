import asyncio
import base64
import copy
import datetime
import os
import traceback
from typing import Dict, List, Optional

from bs4 import BeautifulSoup
import httpx
import openai
from log import appLogger
from database import db
from googleapiclient.discovery import build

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
    current_time = (datetime.datetime.utcnow() + datetime.timedelta(hours=8)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    prompt = f"You are ChatGPT Telegram bot. ChatGPT is a large language model trained by OpenAI, based on the GPT-4 architecture. Answer as concisely as possible. Knowledge cutoff: Dec 2023. Current Beijing Time: {current_time}"
    return prompt


async def completion(
    chat_history,
    model,
    chat_id,
    msg_id,
    prompt: Optional[str] = None,
    search: Optional[bool] = False,
):  # chat_history = [user, ai, user, ai, ..., user]
    if prompt is None:
        prompt = get_prompt(model)

    if search:
        content_set: List[List[str]] = []
        context_len = 0
        ## start Google Search
        # step 1: search google
        try:
            question_list = [c for idx, c in enumerate(chat_history) if idx % 2 == 0]
            google_question = question_list[-1]
            yield f"【谷歌搜索】 {google_question}\n"
            result = google_search(google_question)
        except Exception as e:
            appLogger.error(f"[谷歌搜索] get google error {e}")

        # step 2: get webpage content
        tasks = [async_crawler(search_dict) for search_dict in result]
        crawler_results = await asyncio.gather(*tasks)
        tmp_content_set = [elem for elem in crawler_results if elem is not None]

        # step 3: length limit
        for elem in tmp_content_set:
            url, title, snippet, content = elem[0], elem[1], elem[2], elem[3]
            try:
                if len(content) > PAGE_LIMIT:
                    content = content[:PAGE_LIMIT] + "..."

                if context_len + len(content) < GPT_INPUT_LIMIT * 0.9:
                    content_set.append([url, title, snippet, content])
                    context_len += len(content)
                else:
                    break
            except Exception:
                traceback.print_exc()

        websearch_list = []
        for idx, elem in enumerate(content_set):
            url = elem[0]
            title = elem[1]
            snippet = elem[2]
            content = elem[3]
            item = f"[{idx+1}] url: {url}  title: {title} snippet: {snippet} content: {content}"
            websearch_list.append(item)
        web_results = "\n".join(websearch_list)

        current_time = datetime.datetime.now(
            tz=datetime.timezone(datetime.timedelta(hours=8))
        ).strftime("%Y-%m-%d %H:%M:%S")

        prompt = f"""Web search results:

{web_results}

Current Beijing date: {current_time}

Instructions: You are {DEFAULT_MODEL} Telegram bot, trained by OPENAI. Answer as concisely as possible. You can use the provided web search results if you do not know the answer. Make sure to cite results using [^index] (e.g. [^1] [^2]) notation after the reference.
请使用中文回复。
"""

    assert len(chat_history) % 2 == 1
    messages = [{"role": "system", "content": prompt}]
    roles = ["user", "assistant"]
    role_id = 0
    for msg in chat_history:
        messages.append({"role": roles[role_id], "content": msg})
        role_id = 1 - role_id

    appLogger.info("Request (chat_id=%r, msg_id=%r): %s", chat_id, msg_id, messages)
    stream = await aclient.chat.completions.create(
        model=model, messages=messages, stream=True
    )
    finished = False
    async for response in stream:
        # appLogger.info('Response (chat_id=%r, msg_id=%r): %s', chat_id, msg_id, response)
        assert not finished
        obj = response.choices[0]
        if obj.delta.role is not None:
            if obj.delta.role != "assistant":
                raise ValueError("Role error")
        if obj.delta.content is not None:
            yield obj.delta.content
        if obj.finish_reason is not None or (
            "finish_details" in obj.model_extra and obj.finish_details is not None
        ):
            appLogger.info(f"{obj.delta}")
            assert all(
                item is None or item == ""
                for item in [
                    obj.delta.content,
                    obj.delta.function_call,
                    obj.delta.role,
                    obj.delta.tool_calls,
                ]
            )
            finish_reason = obj.finish_reason
            if "finish_details" in obj.model_extra and obj.finish_details is not None:
                assert finish_reason is None
                finish_reason = obj.finish_details["type"]
            if finish_reason == "length":
                yield "\n\n[!] Error: Output truncated due to limit"
            elif finish_reason == "stop":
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
            appLogger.error(
                "History message not found (chat_id=%r, msg_id=%r)", chat_id, msg_id
            )
            return None, None
        is_bot, message, reply_id, *params = db[key]
        if params:
            model = params[0]
        if is_bot != should_be_bot:
            appLogger.error(
                "Role does not match (chat_id=%r, msg_id=%r)", chat_id, msg_id
            )
            return None, None
        if isinstance(message, list):
            new_message = []
            for obj in message:
                if obj["type"] == "text":
                    new_message.append(obj)
                else:
                    raise ValueError("Unknown message type in chat history")
            message = new_message
        messages.append(message)
        should_be_bot = not should_be_bot
        if reply_id is None:
            break
        msg_id = reply_id
    if len(messages) % 2 != 1:
        appLogger.error(
            "First message not from user (chat_id=%r, msg_id=%r)", chat_id, msg_id
        )
        return None, None
    return messages[::-1], model


def google_search(search_term, **kwargs) -> List[Dict[str, str]]:
    if GOOGLE_API_KEY is None or GOOGLE_CSE_ID is None:
        appLogger.error("google search api key or cse id is not set")
        return []
    appLogger.info(f"google search: {search_term}")
    service = build("customsearch", "v1", developerKey=GOOGLE_API_KEY)
    try:
        res = service.cse().list(q=search_term, cx=GOOGLE_CSE_ID, **kwargs).execute()
        result = []
        items = res["items"]
        for item in items[: min(len(items), GPT_INPUT_LIMIT // PAGE_LIMIT + 2)]:
            appLogger.info(
                f"google result: {item['title']} url: {item['link']} snippet: {item.get('snippet', '')}"
            )
            elem = {
                "title": item["title"],
                "snippet": item.get("snippet", ""),
                "url": item["link"],
            }
            result.append(elem)
        return result
    except Exception as e:
        traceback.print_exc()
        appLogger.error(f"goole search error: {e}")
        return []


async def async_crawler(search_dict: Dict[str, str]) -> Optional[List[str]]:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/114.0.0.0 Safari/537.36 Edg/114.0.1823.67",
        "referer": "https://www.google.com/",
    }
    async with httpx.AsyncClient(headers=headers, follow_redirects=True) as client:
        try:
            url = search_dict["url"]
            title = search_dict["title"]
            snippet = search_dict["snippet"]

            response = await client.get(url)
            # 处理响应数据
            context_para = [f"Title: {title}", f"Snippet: {snippet}", "Content:"]
            appLogger.info(f"crawler get {title} {url}")

            soup = BeautifulSoup(response.text, "html.parser")
            for elem in soup.find_all(
                ["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "tr", "article"]
            ):
                text = elem.get_text(strip=True, separator=" ")
                if len(text) <= 15:
                    continue
                context_para.append(text)

            article_msg = " ".join(context_para)
            return [url, title, snippet, article_msg]
        except Exception as e:
            appLogger.error(f"get {url} error: {str(e)}")
            return None
