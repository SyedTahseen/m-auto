import asyncio
import html
import logging

import aiohttp
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from chatroom import iter_chatroom_pages
from common import MEEFF_API, NOT_AUTHORIZED_TEXT, meeff_headers, safe_edit_text

logger = logging.getLogger(__name__)

UNSUBSCRIBE_URL = f"{MEEFF_API}/chatroom/unsubscribe/v1"


async def unsubscribe_chatroom(session, token, chatroom_id):
    payload = {"chatRoomId": chatroom_id, "locale": "en"}
    async with session.post(UNSUBSCRIBE_URL, json=payload, headers=meeff_headers(token)) as resp:
        if resp.status != 200:
            logger.error("Failed to unsubscribe chatroom: %s", resp.status)
            return None
        return await resp.json()


async def unsubscribe_everyone(token, status_message=None, bot=None, chat_id=None):
    total_unsubscribed = 0
    connector = aiohttp.TCPConnector(limit=30)
    async with aiohttp.ClientSession(connector=connector) as session:
        async for chatrooms in iter_chatroom_pages(session, token):
            await asyncio.gather(*[unsubscribe_chatroom(session, token, c["_id"]) for c in chatrooms])
            total_unsubscribed += len(chatrooms)
            if bot and chat_id and status_message:
                await bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=status_message.message_id,
                    text=f"Total chatrooms unsubscribed: {total_unsubscribed}",
                )
            logger.info("Unsubscribed %d chatrooms.", len(chatrooms))
    logger.info("Finished unsubscribing. Total chatrooms unsubscribed: %d", total_unsubscribed)
    if bot and chat_id and status_message:
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=status_message.message_id,
            text=f"Finished unsubscribing. Total chatrooms unsubscribed: {total_unsubscribed}",
        )
    return total_unsubscribed


async def unsubscribe_command_handler(message, has_valid_access, get_current_account, get_tokens):
    user_id = message.chat.id
    if not has_valid_access(user_id):
        await message.reply(NOT_AUTHORIZED_TEXT)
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
            InlineKeyboardButton(text="All", callback_data="unsubscribe_all"),
        ],
        [InlineKeyboardButton(text="Cancel", callback_data="unsubscribe_cancel")],
    ])
    await message.reply("How would you like to unsubscribe from chatrooms?", reply_markup=markup)


async def handle_unsubscribe_callback(
    callback_query, bot, user_id,
    get_current_account, get_tokens, unsubscribe_everyone_fn,
):
    data = callback_query.data
    if data == "unsubscribe_current":
        await callback_query.answer("Processing...")
        token = await get_current_account(user_id)
        if not token:
            await safe_edit_text(callback_query.message, "No active account found.")
            return True
        tokens = await get_tokens(user_id)
        account_name = next((t["name"] for t in tokens if t["token"] == token), "Unknown")
        status_message = await safe_edit_text(
            callback_query.message,
            f"<b>Account:</b> {html.escape(account_name)}\nUnsubscribing from chatrooms...", parse_mode="HTML",
        )
        unsub_count = await unsubscribe_everyone_fn(
            token, status_message=status_message, bot=bot, chat_id=user_id
        )
        await safe_edit_text(
            status_message,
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
            [InlineKeyboardButton(text="Cancel", callback_data="unsubscribe_cancel")],
        ])
        await safe_edit_text(
            callback_query.message,
            f"You chose to unsubscribe from all chatrooms in:\n{acc_line}\n\nPress Confirm to proceed.",
            reply_markup=markup,
            parse_mode="HTML",
        )
        return True

    if data == "unsubscribe_confirm":
        await callback_query.answer("Processing...")
        status_message = await safe_edit_text(
            callback_query.message, "Unsubscribing from all chatrooms, please wait..."
        )
        tokens = await get_tokens(user_id)
        if not tokens:
            await safe_edit_text(status_message, "No accounts found.")
            return True
        per_account_counts, total_unsubscribed = [], 0
        for idx, token_info in enumerate(tokens):
            account_name = token_info.get("name", f"Account {idx + 1}")
            await safe_edit_text(
                status_message,
                f"<b>Account:</b> {html.escape(account_name)}\nUnsubscribing from chatrooms...",
                parse_mode="HTML",
            )
            unsub_count = await unsubscribe_everyone_fn(
                token_info["token"], status_message=status_message, bot=bot, chat_id=user_id
            )
            per_account_counts.append(unsub_count)
            total_unsubscribed += unsub_count
            await safe_edit_text(
                status_message,
                f"<b>Account:</b> {html.escape(account_name)}\nUnsubscribed from {unsub_count} chatrooms.",
                parse_mode="HTML",
            )
        summary_text = (
            f"Total Account: {len(tokens)}\n"
            f"Unsubscribed from {total_unsubscribed} chatrooms.\n"
            f"({' | '.join(str(x) for x in per_account_counts)})"
        )
        await safe_edit_text(status_message, summary_text)
        return True

    if data == "unsubscribe_cancel":
        await callback_query.answer("Cancelled.")
        await safe_edit_text(callback_query.message, "Unsubscribe operation cancelled.")
        return True

    return False
