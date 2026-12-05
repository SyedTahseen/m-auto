"""
requests.py — Friend-request runner (single account and parallel all-accounts modes).

Key improvements over the original:
- Eliminated duplicated blocklist / country-filter logic between the two
  worker paths by extracting a _should_skip() helper.
- Safe JSON parsing on API responses (content_type=None everywhere).
- Shared aiohttp session per worker run (was creating a new session per user).
- Rate-limit (LikeExceeded) stops cleanly without busy-looping.
"""

import asyncio
import json
import logging
import time
from datetime import datetime, timezone

import aiohttp
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup
from dateutil import parser as dateutil_parser

import ui
from blocklist import should_skip_blocked
from countries import should_include_user
from db import get_user_filters, get_explore_url

logger = logging.getLogger(__name__)


class MissingExploreUrlError(Exception):
    """Raised when no explore URL has been saved for the user."""

class RequestExceededError(Exception):
    """Raised when the API returns HTTP 429 / errorCode RequestExceeded."""

class NoMoreUsersError(Exception):
    """Raised when the API returns an empty user list with hasMore=false."""

class AuthRequiredError(Exception):
    """Raised when the API returns errorCode AuthRequired (token expired / logged out)."""


_MEEFF_ANSWER_URL = "https://api.meeff.com/user/undoableAnswer/v5/?userId={user_id}&isOkay=1"
_MEEFF_FILTER_URL = "https://api.meeff.com/user/updateFilter/v1"
_FILTER_PUSH_INTERVAL = 7

SPEED_LEVELS: dict[str, tuple[str, float]] = {
    "default": ("Default (3s)", 3.0),
    "turbo":   ("Turbo (0.02s)", 0.02),
}

# Telegram allows roughly one message per second per chat, and edits of the status
# message count towards it. Progress edits (every UPDATE_INTERVAL) plus profile cards
# (every CARD_MIN_INTERVAL) therefore stay well under one call per second.
UPDATE_INTERVAL = 3
CARD_MIN_INTERVAL = 2.0
_TG_MESSAGE_LIMIT = 4096
_CARD_SEPARATOR = "\n\n"
_CARD_MAX_BACKLOG = 3 * _TG_MESSAGE_LIMIT   # characters held back before old cards are dropped
_CARD_MAX_FLUSH_WAIT = 10.0                 # longest flood-wait we will sit out at the end of a run


REQUESTS_CHOICE_MARKUP = ui.scope_markup("requests")
REQUESTS_ALL_CONFIRM_MARKUP = ui.confirm_markup("requests")
STOP_MARKUP = ui.stop_markup("stop")


def get_speed_markup(current_speed: str | None = None) -> InlineKeyboardMarkup:
    buttons = [
        ui.button(f"{title} [on]" if key == current_speed else title, f"speed_{key}")
        for key, (title, _) in SPEED_LEVELS.items()
    ]
    buttons.append(ui.button("Custom", "speed_custom"))
    return ui.keyboard(buttons)


def _time_ago(dt_str: str | None) -> str:
    if not dt_str:
        return "N/A"
    try:
        diff = datetime.now(timezone.utc) - dateutil_parser.isoparse(dt_str)
        minutes = int(diff.total_seconds() // 60)
        if minutes < 1:
            return "just now"
        if minutes < 60:
            return f"{minutes} min ago"
        hours = minutes // 60
        if hours < 24:
            return f"{hours} hr ago"
        return f"{hours // 24} day(s) ago"
    except Exception:
        return "unknown"


def format_user(user: dict) -> str:
    last_active = _time_ago(user.get("recentAt"))
    height = ui.esc(str(user.get("height", "N/A")))
    if "|" in height:
        h_val, h_unit = height.split("|", 1)
        height = f"{h_val.strip()} {h_unit.strip()}"
    photos = " ".join(
        f"<a href='{ui.esc(url)}'>Photo</a>" for url in user.get("photoUrls", [])
    )
    return (
        f"<b>Name:</b> {ui.esc(user.get('name', 'N/A'))}\n"
        f"<b>ID:</b> <code>{ui.esc(user.get('_id', 'N/A'))}</code>\n"
        f"<b>Nationality:</b> {ui.esc(user.get('nationalityCode', 'N/A'))}\n"
        f"<b>Height:</b> {height}\n"
        f"<b>Description:</b> {ui.esc(user.get('description', 'N/A'))}\n"
        f"<b>Birth Year:</b> {ui.esc(str(user.get('birthYear', 'N/A')))}\n"
        f"<b>Platform:</b> {ui.esc(user.get('platform', 'N/A'))}\n"
        f"<b>Profile Score:</b> {ui.esc(str(user.get('profileScore', 'N/A')))}\n"
        f"<b>Distance:</b> {ui.esc(str(user.get('distance', 'N/A')))} km\n"
        f"<b>Language Codes:</b> {ui.esc(', '.join(user.get('languageCodes', [])))}\n"
        f"<b>Last Active:</b> {last_active}\n"
        f"Photos: {photos}"
    )


def _format_time(start: datetime, end: datetime) -> str:
    total = int((end - start).total_seconds())
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m}m {s}s"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def format_progress_single(account_name: str, added: int, skipped: int) -> str:
    return (
        f"{ui.status_header('RUNNING', account_name)}\n"
        f"{ui.tree([('Sent', added), ('Skipped', skipped)])}\n\n"
        f"{ui.TAP_STOP}"
    )


def _format_result_single(account_name: str, added: int, skipped: int,
                           start: datetime, end: datetime,
                           like_exceeded: bool = False,
                           no_more_users: bool = False,
                           stopped_by_user: bool = False) -> str:
    header = ui.status_header("STOPPED" if stopped_by_user else "DONE", account_name)
    if like_exceeded:
        extra = f"\n<b>{ui.QUOTA_REACHED}</b>"
    elif no_more_users:
        extra = f"\n<b>{ui.NO_MORE_USERS}</b>"
    else:
        extra = ""
    return (
        f"{header}{extra}\n"
        f"{ui.tree([('Sent', added), ('Skipped', skipped), ('Time', _format_time(start, end))])}"
    )


def _account_result_line(i: int, name: str, acc: dict) -> str:
    """'1. Name: 5 sent, 2 skipped (status)' — shared by the live and final multi-account views."""
    s = f"{i + 1}. {ui.esc(name)}: {acc['added']} sent, {acc['skipped']} skipped"
    if acc.get("exceeded"):
        s += " <b>(⏳ Quota Reached)</b>"
    elif acc.get("no_more"):
        s += " <b>(✅ No More Users)</b>"
    elif acc.get("auth_error"):
        s += " <b>(🔒 Logged Out)</b>"
    return s


def format_progress(accounts: list[dict], names: list[str]) -> str:
    lines = [ui.status_header("RUNNING", "All Accounts")]
    lines.extend(_account_result_line(i, names[i], acc) for i, acc in enumerate(accounts))
    lines.append(f"\n{ui.TAP_STOP}")
    return "\n".join(lines)


def _format_result(accounts: list[dict], names: list[str],
                   start: datetime, end: datetime,
                   stopped_by_user: bool = False) -> str:
    lines = [ui.status_header("STOPPED" if stopped_by_user else "DONE", "All Accounts")]
    lines.extend(_account_result_line(i, names[i], acc) for i, acc in enumerate(accounts))
    lines.append(f"Time: {_format_time(start, end)}")
    return "\n".join(lines)


async def safe_edit(bot, chat_id, msg_id, text, markup=None) -> None:
    try:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=msg_id, text=text,
            reply_markup=markup, parse_mode="HTML",
        )
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            logger.warning("safe_edit: %s", e)
    except Exception as e:
        logger.warning("safe_edit unexpected: %s", e)


class CardBuffer:
    """Delivers profile cards to one chat without tripping Telegram's flood control.

    Sending one message per processed user (up to ~50/s at Turbo speed) gets rate-limited,
    which silently drops cards and delays the bot's replies to button presses. Instead,
    cards are collected and sent at most once per `min_interval` seconds, several to a
    message (up to Telegram's 4096-character limit). At slow speeds every card still goes
    out immediately on its own. If the backlog outgrows a few messages the oldest cards
    are dropped and a one-line note says how many.

    Share one instance between all workers of a run: the limit is per chat.
    """

    def __init__(self, bot, chat_id, min_interval: float = CARD_MIN_INTERVAL):
        self._bot = bot
        self._chat_id = chat_id
        self._min_interval = min_interval
        self._pending: list[str] = []
        self._pending_chars = 0
        self._dropped = 0
        self._last_sent = float("-inf")
        self._blocked_until = 0.0
        self._lock = asyncio.Lock()

    def add(self, card: str) -> None:
        self._pending.append(card)
        self._pending_chars += len(card)
        while self._pending_chars > _CARD_MAX_BACKLOG and len(self._pending) > 1:
            self._pending_chars -= len(self._pending.pop(0))
            self._dropped += 1

    def _ready_at(self) -> float:
        return max(self._blocked_until, self._last_sent + self._min_interval)

    def _take_chunk(self) -> str:
        parts: list[str] = []
        size = 0
        while self._pending:
            card = self._pending[0]
            extra = len(card) + (len(_CARD_SEPARATOR) if parts else 0)
            if parts and size + extra > _TG_MESSAGE_LIMIT:
                break
            parts.append(self._pending.pop(0))
            self._pending_chars -= len(card)
            size += extra
        return _CARD_SEPARATOR.join(parts)

    async def _send_one(self) -> None:
        chunk = self._take_chunk()
        try:
            await self._bot.send_message(self._chat_id, chunk, parse_mode="HTML")
            self._last_sent = time.monotonic()
        except TelegramRetryAfter as e:
            # Keep the cards; try again once Telegram's wait is over.
            self._blocked_until = time.monotonic() + e.retry_after
            self._pending.insert(0, chunk)
            self._pending_chars += len(chunk)
        except Exception as e:
            logger.warning("Could not send profile cards: %s", e)
            self._last_sent = time.monotonic()

    async def flush(self, force: bool = False) -> None:
        """Send due cards. `force=True` drains everything (end of run), pacing the messages."""
        if not self._pending and not (force and self._dropped):
            return
        if not force:
            # Non-blocking: if another worker is already sending, let it.
            if self._lock.locked() or time.monotonic() < self._ready_at():
                return
            async with self._lock:
                if self._pending and time.monotonic() >= self._ready_at():
                    await self._send_one()
            return

        async with self._lock:
            if self._dropped:
                self._pending.append(
                    f"ℹ️ {self._dropped} more profile(s) not shown (Telegram rate limit)."
                )
                self._dropped = 0
            while self._pending:
                wait = self._ready_at() - time.monotonic()
                if wait > _CARD_MAX_FLUSH_WAIT:
                    logger.warning("Giving up on %s unsent profile messages (flood wait).",
                                   len(self._pending))
                    self._pending.clear()
                    self._pending_chars = 0
                    break
                if wait > 0:
                    await asyncio.sleep(wait)
                await self._send_one()


async def _send_like(session: aiohttp.ClientSession, headers: dict, target_id: str) -> dict | None:
    """Send one like. Returns the parsed response, or None on a network/parse error."""
    try:
        async with session.get(_MEEFF_ANSWER_URL.format(user_id=target_id), headers=headers) as resp:
            return await resp.json(content_type=None)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
        logger.warning("like request failed for %s: %s", target_id, e)
        return None


async def _fetch_users(session: aiohttp.ClientSession, token: str, user_id=None) -> list:
    url = await get_explore_url(user_id) if user_id is not None else None
    if not url:
        raise MissingExploreUrlError()
    headers = {"meeff-access-token": token, "Connection": "keep-alive"}
    try:
        async with session.get(url, headers=headers) as resp:
            if resp.status == 429:
                raise RequestExceededError()
            body = await resp.json(content_type=None)
            error_code = body.get("errorCode")
            if error_code == "RequestExceeded":
                raise RequestExceededError()
            if error_code == "AuthRequired":
                raise AuthRequiredError()
            users = body.get("users", [])
            if not users and not body.get("hasMore", True):
                raise NoMoreUsersError()
            return users
    except (MissingExploreUrlError, RequestExceededError, NoMoreUsersError, AuthRequiredError):
        raise
    except Exception as e:
        logger.warning("fetch_users error: %s", e)
        return []


async def _push_filters(session: aiohttp.ClientSession, user_id, token: str) -> None:
    filters = await get_user_filters(user_id, token)
    if not filters:
        return
    headers = {
        "User-Agent": "okhttp/4.12.0",
        "Accept-Encoding": "gzip",
        "meeff-access-token": token,
        "content-type": "application/json; charset=utf-8",
    }
    try:
        async with session.post(_MEEFF_FILTER_URL, data=json.dumps(filters), headers=headers) as resp:
            if resp.status != 200:
                logger.warning("filter push failed: %s", resp.status)
    except Exception as e:
        logger.warning("filter push error: %s", e)


async def _should_skip(user_id, user_data: dict) -> bool:
    """
    Return True if this user should be skipped.
    Checks blocklist (active mode adds to temporary list) and country filter.
    """
    if await should_skip_blocked(user_id, user_data["_id"]):
        return True
    return not await should_include_user(user_id, user_data)


async def run_requests_single(user_id, state: dict, bot, token: str,
                               account_name: str, speed: float) -> None:
    start_time = datetime.now()
    added = 0
    skipped = 0
    last_text: str | None = None
    last_update_time = 0
    like_exceeded = False
    no_more_users = False
    sent_since_filter = 0
    cards = CardBuffer(bot, user_id)

    async def _update(force: bool = False) -> None:
        nonlocal last_text, last_update_time
        if state.get("finalized"):
            return
        now = time.time()
        text = format_progress_single(account_name, added, skipped)
        if force or (text != last_text and now - last_update_time > UPDATE_INTERVAL):
            last_text = text
            last_update_time = now
            await safe_edit(bot, user_id, state["status_message_id"], text, STOP_MARKUP)

    headers = {"meeff-access-token": token, "Connection": "keep-alive"}
    connector = aiohttp.TCPConnector(limit=10)
    async with aiohttp.ClientSession(connector=connector) as session:
        while state.get("running", True):
            try:
                users = await _fetch_users(session, token, user_id)
            except MissingExploreUrlError:
                state["running"] = False
                state["finalized"] = True
                await cards.flush(force=True)
                await safe_edit(
                    bot, user_id, state["status_message_id"],
                    ui.NO_EXPLORE_URL,
                )
                return
            except RequestExceededError:
                state["running"] = False
                like_exceeded = True
                break
            except NoMoreUsersError:
                state["running"] = False
                no_more_users = True
                break
            except AuthRequiredError:
                state["running"] = False
                state["finalized"] = True
                await cards.flush(force=True)
                await safe_edit(
                    bot, user_id, state["status_message_id"],
                    ui.account_logged_out(account_name),
                )
                return
            if not users:
                await asyncio.sleep(2)
                continue

            for user in users:
                if not state.get("running", True):
                    break

                if await _should_skip(user_id, user):
                    skipped += 1
                    await _update()
                    continue

                data = await _send_like(session, headers, user["_id"])
                if data is None:
                    # Network error: don't count it, and back off briefly.
                    await asyncio.sleep(1)
                    continue

                if data.get("errorCode") == "LikeExceeded":
                    like_exceeded = True
                    state["running"] = False
                    break

                added += 1
                sent_since_filter += 1
                if sent_since_filter >= _FILTER_PUSH_INTERVAL:
                    sent_since_filter = 0
                    await _push_filters(session, user_id, token)

                cards.add(format_user(user))
                await cards.flush()

                await _update()
                if speed > 0:
                    await asyncio.sleep(speed)

            if speed > 0:
                await asyncio.sleep(speed)

    await cards.flush(force=True)
    end_time = datetime.now()
    state["finalized"] = True
    await safe_edit(
        bot, user_id, state["status_message_id"],
        _format_result_single(
            account_name, added, skipped, start_time, end_time,
            like_exceeded=like_exceeded,
            no_more_users=no_more_users,
            stopped_by_user=state.get("stopped_by_user", False),
        ),
    )


async def run_requests_parallel(user_id, bot, tokens: list[dict],
                                 status_message_id: int, state: dict, speed: float) -> None:
    start_time = datetime.now()
    accounts = [{"added": 0, "skipped": 0, "exceeded": False, "no_more": False, "auth_error": False, "running": True} for _ in tokens]
    names = [tok.get("name", f"Account {i+1}") for i, tok in enumerate(tokens)]
    state["per_account"] = accounts
    state["account_names"] = names
    last_text: str | None = None
    last_update_time = 0
    cards = CardBuffer(bot, user_id)  # one buffer for all workers: the limit is per chat

    async def _update(force: bool = False) -> None:
        nonlocal last_text, last_update_time
        if state.get("finalized"):
            return
        now = time.time()
        text = format_progress(accounts, names)
        if force or (text != last_text and now - last_update_time > UPDATE_INTERVAL):
            last_text = text
            last_update_time = now
            await safe_edit(bot, user_id, status_message_id, text, STOP_MARKUP)

    async def _worker(idx: int, token_obj: dict) -> None:
        acc = accounts[idx]
        token = token_obj["token"]
        name = names[idx]
        sent_since_filter = 0
        headers = {"meeff-access-token": token, "Connection": "keep-alive"}
        connector = aiohttp.TCPConnector(limit=10)
        async with aiohttp.ClientSession(connector=connector) as session:
            while acc["running"] and state.get("running", True):
                try:
                    users = await _fetch_users(session, token, user_id)
                except MissingExploreUrlError:
                    acc["running"] = False
                    state["running"] = False
                    await safe_edit(
                        bot, user_id, status_message_id,
                        ui.NO_EXPLORE_URL,
                    )
                    return
                except RequestExceededError:
                    acc["exceeded"] = True
                    acc["running"] = False
                    await _update(force=True)
                    return
                except NoMoreUsersError:
                    acc["no_more"] = True
                    acc["running"] = False
                    await _update(force=True)
                    return
                except AuthRequiredError:
                    acc["auth_error"] = True
                    acc["running"] = False
                    await _update(force=True)
                    return
                if not users:
                    await asyncio.sleep(2)
                    continue

                for user in users:
                    if not acc["running"] or not state.get("running", True):
                        break

                    if await _should_skip(user_id, user):
                        acc["skipped"] += 1
                        await _update()
                        continue

                    data = await _send_like(session, headers, user["_id"])
                    if data is None:
                        await asyncio.sleep(1)
                        continue

                    if data.get("errorCode") == "LikeExceeded":
                        acc["exceeded"] = True
                        acc["running"] = False
                        await _update(force=True)
                        return

                    acc["added"] += 1
                    sent_since_filter += 1
                    if sent_since_filter >= _FILTER_PUSH_INTERVAL:
                        sent_since_filter = 0
                        await _push_filters(session, user_id, token)

                    cards.add(format_user(user))
                    await cards.flush()

                    await _update()
                    if speed > 0:
                        await asyncio.sleep(speed)

                if speed > 0:
                    await asyncio.sleep(speed)

        await _update(force=True)

    state["finalized"] = False
    await safe_edit(bot, user_id, status_message_id, format_progress(accounts, names), STOP_MARKUP)
    await asyncio.gather(*(_worker(idx, tok) for idx, tok in enumerate(tokens)))
    await cards.flush(force=True)
    end_time = datetime.now()
    state["finalized"] = True
    await safe_edit(
        bot, user_id, status_message_id,
        _format_result(accounts, names, start_time, end_time,
                       stopped_by_user=state.get("stopped_by_user", False)),
    )


async def _start_current_run(user_id, state: dict, bot, current_token: str,
                              account_name: str, speed: float, reply_target) -> None:
    state.update({"running": True, "finalized": False, "mode": "current", "skipped_count": 0})
    if hasattr(reply_target, "edit_text"):
        status_msg = await reply_target.edit_text(
            format_progress_single(account_name, 0, 0), reply_markup=STOP_MARKUP, parse_mode="HTML"
        )
    else:
        status_msg = await reply_target.answer(
            format_progress_single(account_name, 0, 0), reply_markup=STOP_MARKUP, parse_mode="HTML"
        )
    state["status_message_id"] = status_msg.message_id
    try:
        await bot.pin_chat_message(chat_id=user_id, message_id=status_msg.message_id)
        state["pinned_message_id"] = status_msg.message_id
    except Exception:
        pass

    await run_requests_single(user_id, state, bot, current_token, account_name, speed)

    pin_id = state.pop("pinned_message_id", None)
    if pin_id:
        try:
            await bot.unpin_chat_message(chat_id=user_id, message_id=pin_id)
        except Exception:
            pass
    _cleanup_state(state)


async def _start_all_run(user_id, state: dict, bot, tokens: list[dict],
                          speed: float, reply_target) -> None:
    state.update({"running": True, "finalized": False, "mode": "all"})
    init_names = [tok.get("name", f"Account {i+1}") for i, tok in enumerate(tokens)]
    init_accounts = [{"added": 0, "skipped": 0, "exceeded": False, "no_more": False, "auth_error": False} for _ in tokens]
    if hasattr(reply_target, "edit_text"):
        status_msg = await reply_target.edit_text(
            format_progress(init_accounts, init_names), reply_markup=STOP_MARKUP, parse_mode="HTML"
        )
    else:
        status_msg = await reply_target.answer(
            format_progress(init_accounts, init_names), reply_markup=STOP_MARKUP, parse_mode="HTML"
        )
    try:
        await bot.pin_chat_message(chat_id=user_id, message_id=status_msg.message_id)
        state["pinned_message_id"] = status_msg.message_id
    except Exception:
        pass

    await run_requests_parallel(user_id, bot, tokens, status_msg.message_id, state, speed)

    pin_id = state.pop("pinned_message_id", None)
    if pin_id:
        try:
            await bot.unpin_chat_message(chat_id=user_id, message_id=pin_id)
        except Exception:
            pass
    _cleanup_state(state)


def _cleanup_state(state: dict) -> None:
    state["running"] = False
    for key in ("mode", "stopped_by_user", "per_account", "account_names"):
        state.pop(key, None)


async def handle_custom_speed_message(message, state: dict, bot, get_tokens, get_current_account) -> None:
    user_id = message.from_user.id
    try:
        speed = float(message.text.strip())
        if not (0.01 <= speed <= 30):
            await message.reply("Please enter a value between 0.01 and 30 seconds. Send /cancel to abort.")
            return
    except (ValueError, TypeError):
        await message.reply("Invalid speed. Send a number like 1.5. Send /cancel to abort.")
        return

    state.pop("awaiting_custom_speed", None)
    mode = state.pop("pending_speed_mode", None)

    if mode == "current":
        current_token = await get_current_account(user_id)
        account_name = state.pop("pending_account_name", "Current")
        await _start_current_run(user_id, state, bot, current_token, account_name, speed, message)

    elif mode == "all":
        tokens = await get_tokens(user_id)
        if not tokens:
            await message.reply(ui.NO_ACCOUNTS)
            return
        await _start_all_run(user_id, state, bot, tokens, speed, message)

    else:
        await message.reply("Speed selection is not valid here.")


async def handle_requests_callback(
    callback_query, state: dict, bot, user_id,
    get_current_account, get_tokens, set_current_account, start_markup
) -> bool:
    data = callback_query.data

    async def edit(text: str, markup=None) -> None:
        await callback_query.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
        await callback_query.answer()

    if data == "start":
        await edit(ui.panel("Start Requests", "choose which accounts to run"), REQUESTS_CHOICE_MARKUP)
        return True

    if data == "requests_all":
        tokens = await get_tokens(user_id)
        if not tokens:
            await edit(ui.NO_ACCOUNTS, start_markup)
            return True
        account_list = "\n".join(
            f"{i+1}. {ui.esc(tok.get('name', f'Account {i+1}'))}"
            for i, tok in enumerate(tokens)
        )
        await edit(
            f"<b>Run on All Accounts</b>\n\n"
            f"Runs simultaneously on every account.\n\n<b>Accounts:</b>\n{account_list}\n\n"
            "Press Confirm to proceed.",
            REQUESTS_ALL_CONFIRM_MARKUP,
        )
        state["pending_requests_all"] = True
        return True

    if data == "requests_confirm":
        if not state.get("pending_requests_all"):
            await callback_query.answer(ui.NOTHING_TO_CONFIRM)
            return True
        state["pending_speed_mode"] = "all"
        state.pop("pending_requests_all", None)
        await edit("<b>Select Speed</b>\n\nHow fast should requests be sent?", get_speed_markup())
        return True

    if data == "requests_current":
        if state.get("running"):
            await callback_query.answer(ui.ALREADY_RUNNING)
            return True
        tokens = await get_tokens(user_id)
        if not tokens:
            await edit(ui.NO_ACCOUNTS, start_markup)
            return True
        current_token = await get_current_account(user_id)
        if not current_token:
            await edit(ui.NO_ACTIVE_ACCOUNT, start_markup)
            return True
        account_name = next(
            (tok.get("name", "Current") for tok in tokens if tok["token"] == current_token), "Current"
        )
        state["pending_speed_mode"] = "current"
        state["pending_account_name"] = account_name
        await edit("<b>Select Speed</b>\n\nHow fast should requests be sent?", get_speed_markup())
        return True

    if data == "speed_custom":
        state["awaiting_custom_speed"] = True
        await edit(
            "<b>Custom Speed</b>\n\nSend your delay in seconds (e.g. <code>2.0</code>).\n"
            "Range: 0.01–30\n\nSend /cancel to abort.",
        )
        return True

    if data == "requests_cancel":
        for key in ("pending_requests_all", "pending_speed_mode", "pending_account_name", "awaiting_custom_speed"):
            state.pop(key, None)
        await edit(ui.WELCOME, start_markup)
        return True

    if data == "stop":
        if not state.get("running"):
            await callback_query.answer(ui.NOT_RUNNING)
            return True
        if state.get("finalized"):
            await callback_query.answer(ui.STOPPED)
            return True
        state["finalized"] = True
        state["running"] = False
        state["stopped_by_user"] = True
        # Answer first so the button reacts instantly; unpinning is a slower API call.
        await callback_query.answer(ui.STOPPING)
        pin_id = state.pop("pinned_message_id", None)
        if pin_id:
            try:
                await bot.unpin_chat_message(chat_id=user_id, message_id=pin_id)
            except Exception:
                pass
        return True

    if data.startswith("speed_"):
        selected = data.split("_", 1)[1]
        if selected not in SPEED_LEVELS:
            await edit("Unknown speed selected.")
            return True
        speed_value = SPEED_LEVELS[selected][1]
        mode = state.pop("pending_speed_mode", None)

        if mode == "current":
            current_token = await get_current_account(user_id)
            account_name = state.pop("pending_account_name", "Current")
            tokens = await get_tokens(user_id)
            if not tokens:
                await edit(ui.NO_ACCOUNTS, start_markup)
                return True
            if not current_token:
                await edit(ui.NO_ACTIVE_ACCOUNT, start_markup)
                return True
            await callback_query.answer()
            await _start_current_run(user_id, state, bot, current_token, account_name, speed_value,
                                      callback_query.message)
            return True

        if mode == "all":
            tokens = await get_tokens(user_id)
            if not tokens:
                await edit(ui.NO_ACCOUNTS)
                return True
            await callback_query.answer()
            await _start_all_run(user_id, state, bot, tokens, speed_value, callback_query.message)
            return True

        await edit("Speed selection is not valid here.")
        return True

    return False
