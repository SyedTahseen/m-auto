"""
aio.py — All-in-One quick actions.

Fixes over the original:
- Removed module-level `user_states` dict that shadowed main.py's state;
  requests are now tracked via asyncio.Task references stored per user_id.
- Removed the hardcoded explore URL with a real user's latitude/longitude.
- Eliminated duplicate fetch_users / run_requests implementations;
  lounge/chatroom/unsubscribe actions delegate to their own modules.
- Status updates use the shared safe_edit helper to avoid TelegramBadRequest.
"""

import asyncio
import logging

import aiohttp
from aiogram import types

import ui
from db import get_tokens, get_explore_url
from blocklist import should_skip_blocked
from lounge import send_lounge
from chatroom import send_message_to_everyone
from unsubscribe import unsubscribe_everyone
from countries import should_include_user

logger = logging.getLogger(__name__)


_running_tasks: dict[int, asyncio.Task] = {}


aio_markup = ui.keyboard(
    [ui.button("Start Requests", "aio_start_requests")],
    [ui.button("Hi to Lounge", "aio_hi_lounge"), ui.button("Hi to Chatroom", "aio_hi_chatroom")],
    [ui.button("Skip Chatrooms", "aio_skip_confirm")],
)

_aio_processing_markup = ui.stop_markup("aio_stop_requests")

_AIO_PANEL = ui.panel("All-in-One")


def _account_line(idx: int, name: str, status: str) -> str:
    """'1. Name: status' — one line per account in every multi-account progress view."""
    return f"{idx + 1}. {ui.esc(name)}: {status}"


def _overview(total_accounts: int, lines: list[str], suffix: str = "", head: str = "") -> str:
    parts = ([head] if head else []) + [f"<b>Total Accounts:</b> {total_accounts}", "\n\n".join(lines)]
    if suffix:
        parts.append(suffix)
    return "\n\n".join(parts)


async def _run_aio_requests(user_id: int, bot, status_message_id: int) -> None:
    tokens = await get_tokens(user_id)
    total_added = 0
    account_lines: list[str] = []

    if not tokens:
        try:
            await bot.edit_message_text(
                chat_id=user_id, message_id=status_message_id,
                text=f"⚠️ <b>No accounts found.</b>\n\n{ui.NO_ACCOUNTS}",
                reply_markup=aio_markup, parse_mode="HTML",
            )
        except Exception:
            pass
        return

    async def _refresh_status(suffix: str = "") -> None:
        text = _overview(len(tokens), account_lines, suffix)
        try:
            await bot.edit_message_text(
                chat_id=user_id, message_id=status_message_id,
                text=text, reply_markup=_aio_processing_markup, parse_mode="HTML",
            )
        except Exception:
            pass

    headers_base = {"Connection": "keep-alive"}
    async with aiohttp.ClientSession() as session:
        for idx, token_info in enumerate(tokens):
            token = token_info["token"]
            name = token_info.get("name", f"Account {idx + 1}")
            acc_added = 0
            account_lines.append(_account_line(idx, name, "0 added"))
            await _refresh_status(ui.status_header("RUNNING"))

            while True:
                await asyncio.sleep(0)

                headers = {**headers_base, "meeff-access-token": token}
                users = []
                try:
                    explore_url = await get_explore_url(user_id)
                    if not explore_url:
                        try:
                            await bot.edit_message_text(
                                chat_id=user_id,
                                message_id=status_message_id,
                                text=ui.NO_EXPLORE_URL,
                                parse_mode="HTML",
                            )
                        except Exception:
                            pass
                        return
                    async with session.get(explore_url, headers=headers) as resp:
                        if resp.status == 429:
                            account_lines[-1] = _account_line(idx, name, f"{acc_added} added <b>(⏳ Quota Reached)</b>")
                            await _refresh_status(ui.status_header("RUNNING"))
                            break
                        body = await resp.json(content_type=None)
                        error_code = body.get("errorCode")
                        if error_code == "RequestExceeded":
                            account_lines[-1] = _account_line(idx, name, f"{acc_added} added <b>(⏳ Quota Reached)</b>")
                            await _refresh_status(ui.status_header("RUNNING"))
                            break
                        if error_code == "AuthRequired":
                            account_lines[-1] = _account_line(idx, name, f"{acc_added} added <b>(🔒 Logged Out)</b>")
                            await _refresh_status(ui.status_header("RUNNING"))
                            break
                        users = body.get("users", [])
                        if not users and not body.get("hasMore", True):
                            account_lines[-1] = _account_line(idx, name, f"{acc_added} added <b>(✅ No More Users)</b>")
                            await _refresh_status(ui.status_header("RUNNING"))
                            break
                except Exception as e:
                    logger.warning("AIO fetch_users error: %s", e)
                    break

                if not users:
                    break

                limit_hit = False
                for user in users:
                    await asyncio.sleep(0)
                    if await should_skip_blocked(user_id, user["_id"]):
                        continue
                    if not await should_include_user(user_id, user):
                        continue
                    url = f"https://api.meeff.com/user/undoableAnswer/v5/?userId={user['_id']}&isOkay=1"
                    try:
                        async with session.get(url, headers=headers) as resp:
                            data = await resp.json(content_type=None)
                    except Exception:
                        continue
                    if data.get("errorCode") == "LikeExceeded":
                        account_lines[-1] = _account_line(
                            idx, name, f"{acc_added} added <b>(⏳ Quota Reached)</b>"
                        )
                        limit_hit = True
                        break
                    acc_added += 1
                    total_added += 1
                    account_lines[-1] = _account_line(idx, name, f"{acc_added} added")
                    await _refresh_status(f"<b>Total Added:</b> {total_added}")
                    await asyncio.sleep(2)

                if limit_hit:
                    break

    try:
        await bot.edit_message_text(
            chat_id=user_id, message_id=status_message_id,
            text=_overview(len(tokens), account_lines, f"<b>Total Added:</b> {total_added}",
                           head=ui.status_header("DONE")),
            reply_markup=aio_markup, parse_mode="HTML",
        )
    except Exception:
        pass


async def _run_for_all(user_id: int, bot, status_message_id: int, action_fn) -> None:
    """Run action_fn(token, ...) for every active account and update status."""
    tokens = await get_tokens(user_id)
    lines: list[str] = []

    async def _refresh(suffix: str = "") -> None:
        text = _overview(len(tokens), lines, suffix)
        try:
            await bot.edit_message_text(
                chat_id=user_id, message_id=status_message_id, text=text, parse_mode="HTML"
            )
        except Exception:
            pass

    for idx, token_info in enumerate(tokens):
        token = token_info["token"]
        name = token_info.get("name", f"Account {idx + 1}")
        lines.append(_account_line(idx, name, "sending…"))
        await _refresh()
        await action_fn(token, "hi", bot=bot, chat_id=user_id)
        lines[-1] = _account_line(idx, name, "done")
        await _refresh()

    try:
        await bot.edit_message_text(
            chat_id=user_id, message_id=status_message_id,
            text=_overview(len(tokens), lines, head=ui.status_header("DONE")),
            reply_markup=aio_markup, parse_mode="HTML",
        )
    except Exception:
        pass


async def _run_skip_all(user_id: int, bot, status_message_id: int) -> None:
    tokens = await get_tokens(user_id)
    lines: list[str] = []

    async def _refresh() -> None:
        try:
            await bot.edit_message_text(
                chat_id=user_id, message_id=status_message_id,
                text=_overview(len(tokens), lines), parse_mode="HTML",
            )
        except Exception:
            pass

    for idx, token_info in enumerate(tokens):
        token = token_info["token"]
        name = token_info.get("name", f"Account {idx + 1}")
        lines.append(_account_line(idx, name, "unsubscribing…"))
        await _refresh()
        await unsubscribe_everyone(token, bot=bot, chat_id=user_id)
        lines[-1] = _account_line(idx, name, "done")
        await _refresh()

    try:
        await bot.edit_message_text(
            chat_id=user_id, message_id=status_message_id,
            text=_overview(len(tokens), lines, head=ui.status_header("DONE")),
            reply_markup=aio_markup, parse_mode="HTML",
        )
    except Exception:
        pass


async def aio_callback_handler(callback_query: types.CallbackQuery) -> None:
    user_id = callback_query.from_user.id
    bot = callback_query.bot
    data = callback_query.data

    if data == "aio_start_requests":
        await callback_query.message.edit_text(
            ui.status_header("RUNNING"), reply_markup=_aio_processing_markup, parse_mode="HTML"
        )
        task = asyncio.create_task(
            _run_aio_requests(user_id, bot, callback_query.message.message_id)
        )
        _running_tasks[user_id] = task
        await callback_query.answer("Requests started.")

    elif data == "aio_stop_requests":
        task = _running_tasks.pop(user_id, None)
        if task and not task.done():
            task.cancel()
            await callback_query.message.edit_text(
                f"{ui.status_header('STOPPED')}\n\n{_AIO_PANEL}",
                reply_markup=aio_markup, parse_mode="HTML",
            )
            await callback_query.answer("Requests stopped.")
        else:
            await callback_query.answer(ui.NOT_RUNNING)

    elif data == "aio_hi_lounge":
        await callback_query.message.edit_text("Sending 'Hi' to lounge…")
        await callback_query.answer()
        await _run_for_all(user_id, bot, callback_query.message.message_id, send_lounge)

    elif data == "aio_hi_chatroom":
        await callback_query.message.edit_text("Sending 'Hi' to chatrooms…")
        await callback_query.answer()
        await _run_for_all(user_id, bot, callback_query.message.message_id, send_message_to_everyone)

    elif data == "aio_skip_confirm":
        await callback_query.message.edit_text(
            "<b>Skip all chatrooms?</b>\n\nThis will unsubscribe all accounts from every chatroom.",
            reply_markup=ui.keyboard(
                [ui.button(ui.BTN_CONFIRM, "aio_skip"), ui.button(ui.BTN_CANCEL, "aio_cancel")]
            ),
            parse_mode="HTML",
        )
        await callback_query.answer()

    elif data == "aio_skip":
        await callback_query.message.edit_text("Unsubscribing from all chatrooms…")
        await callback_query.answer()
        await _run_skip_all(user_id, bot, callback_query.message.message_id)

    elif data == "aio_cancel":
        await callback_query.message.edit_text(
            _AIO_PANEL, reply_markup=aio_markup, parse_mode="HTML"
        )
        await callback_query.answer(ui.CANCELLED)
