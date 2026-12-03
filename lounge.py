import asyncio
import html
import logging

import aiohttp
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from chatroom import send_message
from common import MEEFF_API, NOT_AUTHORIZED_TEXT, meeff_headers, safe_edit_text, split_command_messages

logger = logging.getLogger(__name__)

LOUNGE_URL = f"{MEEFF_API}/lounge/dashboard/v1"
CHATROOM_URL = f"{MEEFF_API}/chatroom/open/v2"


async def fetch_lounge_users(session, token):
    params = {"locale": "en"}
    async with session.get(LOUNGE_URL, params=params, headers=meeff_headers(token)) as response:
        if response.status != 200:
            logger.error("Failed to fetch lounge users: %s", response.status)
            return []
        return (await response.json()).get("both", [])


async def open_chatroom(session, token, user_id):
    payload = {"waitingRoomId": user_id, "locale": "en"}
    async with session.post(CHATROOM_URL, json=payload, headers=meeff_headers(token)) as response:
        if response.status != 200:
            logger.error("Failed to open chatroom: %s", response.status)
            return None
        return (await response.json()).get("chatRoom", {}).get("_id")


async def handle_user(session, token, user, messages):
    chatroom_id = await open_chatroom(session, token, user["user"]["_id"])
    if not chatroom_id:
        return False
    for message in messages:
        await send_message(session, token, chatroom_id, message.strip())
    logger.info("Sent messages to %s in chatroom %s.", user["user"].get("name", "Unknown User"), chatroom_id)
    return True


async def send_lounge(token, messages="hi", status_message=None, bot=None, chat_id=None):
    if isinstance(messages, str):
        messages = [msg.strip() for msg in messages.split(",") if msg.strip()]
    sent_count = total_users = 0
    async with aiohttp.ClientSession() as session:
        while True:
            users = await fetch_lounge_users(session, token)
            if not users:
                logger.info("No users found in the lounge.")
                break
            total_users += len(users)
            results = await asyncio.gather(*[
                handle_user(session, token, user, messages) for user in users
            ])
            sent_count += sum(results)
            if bot and chat_id and status_message:
                await bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=status_message.message_id,
                    text=f"Lounge Users: {total_users} Messages sent: {sent_count}",
                )
            if sum(results) == 0:
                logger.info("All users in the lounge are disabled.")
                break
    logger.info("Finished sending messages. Total Lounge Users: %d, Messages sent: %d", total_users, sent_count)
    return sent_count


async def lounge_command_handler(message, has_valid_access, get_current_account, user_states):
    user_id = message.chat.id
    if not has_valid_access(user_id):
        await message.reply(NOT_AUTHORIZED_TEXT)
        return
    token = await get_current_account(user_id)
    if not token:
        await message.reply("No active account found. Please set an account before sending messages.")
        return
    messages = split_command_messages(message.text)
    if not messages:
        await message.reply("Please provide a message to send. Usage: /lounge <message>")
        return
    user_states[user_id]["pending_lounge_message"] = messages
    msg_lines = "\n".join(f"<b>Message:</b> {html.escape(m)}" for m in messages)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="Current", callback_data="lounge_current"),
            InlineKeyboardButton(text="All", callback_data="lounge_all"),
        ],
        [InlineKeyboardButton(text="Cancel", callback_data="lounge_cancel")],
    ])
    await message.reply(
        f"How would you like to send your lounge message?\n\n{msg_lines}",
        reply_markup=markup,
        parse_mode="HTML",
    )


async def handle_lounge_callback(
    callback_query, state, bot, user_id,
    get_current_account, get_tokens, send_lounge_fn,
):
    data = callback_query.data
    if data == "lounge_current":
        await callback_query.answer("Processing...")
        token = await get_current_account(user_id)
        if not token:
            await safe_edit_text(callback_query.message, "No active account found.")
            return True
        tokens = await get_tokens(user_id)
        account_name = next((t["name"] for t in tokens if t["token"] == token), "Unknown")
        status_message = await safe_edit_text(
            callback_query.message,
            f"<b>Account:</b> {html.escape(account_name)}\nMessages sending...", parse_mode="HTML",
        )
        messages = state.get("pending_lounge_message", [])
        sent_count = await send_lounge_fn(
            token, messages, status_message=status_message, bot=bot, chat_id=user_id
        ) or 0
        await safe_edit_text(
            status_message,
            f"<b>Account:</b> {html.escape(account_name)}\nMessages sent successfully ({sent_count}).",
            parse_mode="HTML",
        )
        state.pop("pending_lounge_message", None)
        return True

    if data == "lounge_all":
        await callback_query.answer()
        tokens = await get_tokens(user_id)
        acc_line = "<b>Accounts:</b> " + ", ".join(html.escape(t["name"]) for t in tokens)
        confirm_markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Confirm", callback_data="lounge_confirm")],
            [InlineKeyboardButton(text="Cancel", callback_data="lounge_cancel")],
        ])
        await safe_edit_text(
            callback_query.message,
            f"You chose to send the lounge message to:\n{acc_line}\n\nPress Confirm to proceed.",
            reply_markup=confirm_markup,
            parse_mode="HTML",
        )
        return True

    if data == "lounge_confirm":
        await callback_query.answer("Processing...")
        messages = state.get("pending_lounge_message", [])
        status_message = await safe_edit_text(callback_query.message, "Sending messages, please wait...")
        tokens = await get_tokens(user_id)
        if not tokens:
            await safe_edit_text(status_message, "No accounts found.")
            return True
        per_account_counts, total_sent = [], 0
        for idx, token_info in enumerate(tokens):
            account_name = token_info.get("name", f"Account {idx + 1}")
            await safe_edit_text(
                status_message,
                f"<b>Account:</b> {html.escape(account_name)}\nMessages sending...", parse_mode="HTML",
            )
            sent_count = await send_lounge_fn(
                token_info["token"], messages, status_message=status_message, bot=bot, chat_id=user_id
            ) or 0
            per_account_counts.append(sent_count)
            total_sent += sent_count
            await safe_edit_text(
                status_message,
                f"<b>Account:</b> {html.escape(account_name)}\nMessages sent successfully ({sent_count}).",
                parse_mode="HTML",
            )
        summary_text = (
            f"Total Account: {len(tokens)}\n"
            f"Messages sent successfully ({total_sent}).\n"
            f"({' | '.join(str(x) for x in per_account_counts)})"
        )
        await safe_edit_text(status_message, summary_text)
        state.pop("pending_lounge_message", None)
        return True

    if data == "lounge_cancel":
        await callback_query.answer("Cancelled.")
        state.pop("pending_lounge_message", None)
        await safe_edit_text(callback_query.message, "Lounge message sending cancelled.")
        return True

    return False
