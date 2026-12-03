import logging

from aiogram.exceptions import TelegramBadRequest

logger = logging.getLogger(__name__)

MEEFF_API = "https://api.meeff.com"
FILTER_URL = f"{MEEFF_API}/user/updateFilter/v1"
ANSWER_URL = f"{MEEFF_API}/user/undoableAnswer/v5/?userId={{user_id}}&isOkay=1"
EXPLORE_URL_PREFIX = f"{MEEFF_API}/user/explore/"

USER_AGENT = "okhttp/4.12.0"

NOT_AUTHORIZED_TEXT = "You are not authorized to use this bot."
NO_EXPLORE_URL_TEXT = (
    "⚠️ <b>No Explore URL saved.</b>\n\n"
    "Please send your Explore URL in chat to continue.\n"
    f"It should start with: <code>{EXPLORE_URL_PREFIX}</code>"
)


def meeff_headers(token: str | None = None, *, user_agent: str = USER_AGENT,
                  json_body: bool = True) -> dict:
    headers = {"User-Agent": user_agent, "Accept-Encoding": "gzip"}
    if json_body:
        headers["content-type"] = "application/json; charset=utf-8"
    if token:
        headers["meeff-access-token"] = token
    return headers


def split_command_messages(text: str) -> list[str]:
    body = " ".join(text.split()[1:])
    return [m.strip() for m in body.split(",") if m.strip()]


async def safe_edit_text(message, text: str, **kwargs):
    try:
        return await message.edit_text(text, **kwargs)
    except TelegramBadRequest as e:
        if "message is not modified" in str(e):
            return message
        raise
