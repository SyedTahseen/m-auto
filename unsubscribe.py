"""
unsubscribe.py — Unsubscribe from all chatrooms.
"""

import asyncio
import html
import logging

import aiohttp
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from chatroom import fetch_chatrooms

logger = logging.getLogger(__name__)

UNSUBSCRIBE_URL = "https://api.meeff.com/chatroom/unsubscribe/v1"
_HEADERS = {
    "User-Agent": "okhttp/4.12.0",
    "Accept-Encoding": "gzip",
    "content-type": "application/json; charset=utf-8",
}


async def _unsubscribe_chatroom(session: aiohttp.ClientSession, token: str,
                                chatroom_id: str) -> bool:
    headers = {**_HEADERS, "meeff-access-token": token}
    payload = {"chatRoomId": chatroom_id, "locale": "en"}
    async with session.post(UNSUBSCRIBE_URL, json=payload, headers=headers) as resp:
        if resp.status != 200:
            logger.error("Failed to unsubscribe chatroom %s: %s", chatroom_id, resp.status)
            return False
        return True


async def unsubscribe_everyone(token: str, status_message=None,
                               bot=None, chat_id=None) -> int:
    """Unsubscribe from every chatroom. Returns the total number unsubscribed."""
    total_unsubscribed = 0
    from_date: str | None = None

    connector = aiohttp.TCPConnector(limit=30)
    async with aiohttp.ClientSession(connector=connector) as session:
        while True:
            rooms, next_from_date = await fetch_chatrooms(session, token, from_date)
            if not rooms:
                logger.info("No more chatrooms found.")
                break
            await asyncio.gather(*[
                _unsubscribe_chatroom(session, token, room["_id"])
                for room in rooms
            ])
            total_unsubscribed += len(rooms)

            if bot and chat_id and status_message:
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id,
                        message_id=status_message.message_id,
                        text=f"Total chatrooms unsubscribed: {total_unsubscribed}",
                    )
                except Exception:
                    pass

            logger.info("Unsubscribed %s chatrooms.", len(rooms))
            if not next_from_date:
                break
            from_date = next_from_date

    logger.info("Finished unsubscribing. Total: %s", total_unsubscribed)
    if bot and chat_id and status_message:
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=status_message.message_id,
                text=f"Finished unsubscribing. Total chatrooms unsubscribed: {total_unsubscribed}",
            )
        except Exception:
            pass
    return total_unsubscribed


async def unsubscribe_command_handler(message, has_valid_access, get_current_account,
                                      get_tokens, user_states):
    user_id = message.chat.id
    if not has_valid_access(user_id):
        await message.reply("You are not authorized to use this bot.")
        return
    tokens = await get_tokens(user_id)
    if not tokens:
        await message.reply("No accounts found. Please add an account first.")
        return
    token = await get_current_account(user_id)
    if not token:
        await message.reply("No active account found. Please set an account before unsubscribing.")
        return
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="Current", callback_data="unsubscribe_current"),
            InlineKeyboardButton(text="All",     callback_data="unsubscribe_all"),
        ],
        [InlineKeyboardButton(text="Cancel", callback_data="unsubscribe_cancel")],
    ])
    await message.reply("How would you like to unsubscribe from chatrooms?", reply_markup=markup)


async def handle_unsubscribe_callback(
    callback_query, state, bot, user_id,
    get_current_account, get_tokens, unsubscribe_everyone_fn,
):
    data = callback_query.data

    if data == "unsubscribe_current":
        await callback_query.answer("Processing...")
        token = await get_current_account(user_id)
        tokens = await get_tokens(user_id)
        account_name = next((t["name"] for t in tokens if t["token"] == token), "Unknown")
        status_message = await callback_query.message.edit_text(
            f"<b>Account:</b> {html.escape(account_name)}\nUnsubscribing from chatrooms...",
            parse_mode="HTML",
        )
        unsub_count = await unsubscribe_everyone_fn(
            token, status_message=status_message, bot=bot, chat_id=user_id
        )
        await status_message.edit_text(
            f"<b>Account:</b> {html.escape(account_name)}\nUnsubscribed from {unsub_count} chatrooms.",
            parse_mode="HTML",
        )
        return True

    if data == "unsubscribe_all":
        await callback_query.answer()
        tokens = await get_tokens(user_id)
        acc_line = "<b>Accounts:</b> " + ", ".join(html.escape(t["name"]) for t in tokens)
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Confirm", callback_data="unsubscribe_confirm")],
            [InlineKeyboardButton(text="Cancel",  callback_data="unsubscribe_cancel")],
        ])
        await callback_query.message.edit_text(
            f"You chose to unsubscribe from all chatrooms in:\n{acc_line}\n\nPress Confirm to proceed.",
            reply_markup=markup,
            parse_mode="HTML",
        )
        state["unsubscribe_send_type"] = "unsubscribe_all"
        return True

    if data == "unsubscribe_confirm":
        await callback_query.answer("Processing...")
        status_message = await callback_query.message.edit_text(
            "Unsubscribing from all chatrooms, please wait..."
        )
        tokens = await get_tokens(user_id)
        if not tokens:
            await status_message.edit_text("No accounts found.")
            return True
        per_account_counts = []
        total_unsubscribed = 0
        for idx, token_info in enumerate(tokens):
            account_name = token_info.get("name", f"Account {idx + 1}")
            await status_message.edit_text(
                f"<b>Account:</b> {html.escape(account_name)}\nUnsubscribing from chatrooms...",
                parse_mode="HTML",
            )
            unsub_count = await unsubscribe_everyone_fn(
                token_info["token"], status_message=status_message, bot=bot, chat_id=user_id
            )
            per_account_counts.append(unsub_count)
            total_unsubscribed += unsub_count
            await status_message.edit_text(
                f"<b>Account:</b> {html.escape(account_name)}\nUnsubscribed from {unsub_count} chatrooms.",
                parse_mode="HTML",
            )
        summary_text = (
            f"Total Account: {len(tokens)}\n"
            f"Unsubscribed from {total_unsubscribed} chatrooms.\n"
            f"({' | '.join(str(x) for x in per_account_counts)})"
        )
        await status_message.edit_text(summary_text, parse_mode="HTML")
        state.pop("unsubscribe_send_type", None)
        return True

    if data == "unsubscribe_cancel":
        await callback_query.answer("Cancelled.")
        state.pop("unsubscribe_send_type", None)
        await callback_query.message.edit_text("Unsubscribe operation cancelled.")
        return True

    return False
