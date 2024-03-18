import shelve


def open_db(filename: str = "data/database.db") -> shelve.Shelf:
    global db
    db = shelve.open(filename, writeback=True)

    if "whitelist" not in db:
        db["whitelist"] = set()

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


def del_whitelist(chat_id):
    whitelist = db["whitelist"]
    whitelist.discard(chat_id)
    db["whitelist"] = whitelist


def get_whitelist():
    return db["whitelist"]