import asyncio
import logging
import time

from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import AnswerCallbackQuery

logger = logging.getLogger(__name__)

MAX_RETRIES = 3
MAX_WAIT = 60.0
LAG_INTERVAL = 1.0
LAG_WARN = 1.0
SLOW_UPDATE_WARN = 5.0


class RetryAfterMiddleware(BaseRequestMiddleware):

    async def __call__(self, make_request, bot, method):
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                return await make_request(bot, method)
            except TelegramRetryAfter as exc:
                give_up = (
                    attempt == MAX_RETRIES
                    or exc.retry_after > MAX_WAIT
                    or isinstance(method, AnswerCallbackQuery)
                )
                logger.warning(
                    "Telegram rate limit on %s: retry after %ss (%s)",
                    type(method).__name__, exc.retry_after, "giving up" if give_up else "waiting",
                )
                if give_up:
                    raise
                await asyncio.sleep(exc.retry_after + 0.5)


async def slow_update_middleware(handler, event, data):
    started = time.monotonic()
    try:
        return await handler(event, data)
    finally:
        took = time.monotonic() - started
        if took > SLOW_UPDATE_WARN:
            logger.warning("Slow update handled in %.1fs: %s", took, _describe(event))


def _describe(update) -> str:
    callback = getattr(update, "callback_query", None)
    if callback is not None:
        return f"callback {callback.data!r}"
    message = getattr(update, "message", None)
    if message is not None and getattr(message, "text", None):
        return f"message {message.text.split()[0][:30]!r}"
    return "update"


async def monitor_loop_lag() -> None:
    while True:
        before = time.monotonic()
        await asyncio.sleep(LAG_INTERVAL)
        lag = time.monotonic() - before - LAG_INTERVAL
        if lag > LAG_WARN:
            logger.warning("Event loop was blocked for %.1fs", lag)
