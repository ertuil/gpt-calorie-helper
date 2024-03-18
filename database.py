import datetime
import shelve
from typing import List
import atexit


def open_db(filename: str = "data/database.db") -> shelve.Shelf:
    global db
    db = shelve.open(filename, writeback=True)

    if "whitelist" not in db:
        db["whitelist"] = set()
    
    atexit.register(db.close)
    return db


_init = False
if not _init:
    db = open_db()
    _init = True


def is_whitelist(chat_id):
    whitelist = db["whitelist"]
    return chat_id in whitelist


def add_whitelist(chat_id):
    whitelist = db["whitelist"]
    whitelist.add(chat_id)
    db["whitelist"] = whitelist
    db.sync()


def del_whitelist(chat_id):
    whitelist = db["whitelist"]
    whitelist.discard(chat_id)
    db["whitelist"] = whitelist
    db.sync()


def get_whitelist():
    return db["whitelist"]


def add_plan(user_id, plan: str):
    key = f"plan-{user_id}"
    db[key] = plan
    db.sync()


def get_plan(user_id):
    key = f"plan-{user_id}"
    return db.get(key, None)


def get_daily_history(user_id):
    today = datetime.date.today().strftime("%Y-%m-%d")
    key = f"daily-{user_id}-{today}"
    return db.get(key, None)


def reset_daily_history(user_id):
    today = datetime.date.today().strftime("%Y-%m-%d")
    key = f"daily-{user_id}-{today}"
    db[key] = []
    db.sync()


def add_daily_history(user_id, msgs: List[str]):
    today = datetime.date.today().strftime("%Y-%m-%d")
    key = f"daily-{user_id}-{today}"
    if key not in db:
        db[key] = []

    for msg in msgs:
        db[key].append(msg)
    db.sync()


def reset_daily_history_all(user_id):
    kw = f"daily-{user_id}-"
    removed_keys = [k for k in db if k.startswith(kw)]
    for k in removed_keys:
        del db[k]
    db.sync()
