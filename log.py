import logging
import os


def setup_logging():
    logFormatter = logging.Formatter("%(asctime)s %(process)d %(levelname)s %(message)s")

    rootLogger = logging.getLogger()
    LOG_LEVEL = logging.DEBUG if os.getenv("DEBUG", "0") == "1" else logging.INFO

    rootLogger.setLevel(LOG_LEVEL)

    fileHandler = logging.FileHandler("gpt-calorie-helper.log")
    fileHandler.setFormatter(logFormatter)
    rootLogger.addHandler(fileHandler)

    consoleHandler = logging.StreamHandler()
    consoleHandler.setFormatter(logFormatter)
    rootLogger.addHandler(consoleHandler)

    global appLogger
    appLogger = rootLogger.getChild("gpt-calorie-helper")
    return appLogger

appLogger = None
_inited_ = False
if not _inited_:
    appLogger = setup_logging()
    _inited_ = True
