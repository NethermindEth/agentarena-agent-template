"""
Logging to the console and to `LOG_FILE`, shared by every command.
"""

import logging

from agent.config import Settings

_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"

# Libraries that log every HTTP request at INFO; the agent logs what matters itself.
_CHATTY_LOGGERS = ("httpx", "httpcore", "openai")


def configure_logging(config: Settings, console_level: str | None = None) -> None:
    """
    Log at `LOG_LEVEL` to `LOG_FILE` and to the console, or at `console_level` to the console
    when given (the self-test prints its own lines and keeps the console for warnings).
    """
    level = _level(config.log_level)
    file_handler = logging.FileHandler(config.log_file)
    file_handler.setLevel(level)
    console_handler = logging.StreamHandler()
    console_handler.setLevel(_level(console_level) if console_level else level)

    logging.basicConfig(level=level, format=_FORMAT, handlers=[file_handler, console_handler])
    if level > logging.DEBUG:
        for name in _CHATTY_LOGGERS:
            logging.getLogger(name).setLevel(logging.WARNING)


def _level(name: str) -> int:
    """The logging level called `name`, case ignored; INFO for an unknown name."""
    level = logging.getLevelName(name.strip().upper())

    return level if isinstance(level, int) else logging.INFO
