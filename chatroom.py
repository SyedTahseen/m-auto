"""
chatroom.py — Send messages to everyone in all chatrooms.
"""

import asyncio
import html
import logging

import aiohttp
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

logger = logging.getLogger(__name__)

CHATROOM_URL = "https://api.meeff.com/chatroom/dashboard/v1"
MORE_CHATROOMS_URL = "https://api.meeff.com/chatroom/more/v1"
SEND_MESSAGE_URL = "https://api.meeff.com/chat/send/v2"
_HEADERS = {
    "User-Agent": "okhttp/4.12.0",
    "Accept-Encoding": "gzip",
    "content-type": "application/json; charset=utf-8",
}


async def fetch_chatrooms(session: aiohttp.ClientSession, token: str,
                          from_date: str | None = None) -> tuple[list, str | None]:
    """Fetch one page of chatrooms. Returns (rooms, next_from_date)."""
    headers = {**_HEADERS, "meeff-access-token": token}
    if from_date is None:
        params = {"locale": "en"}
        async with session.get(CHATROOM_URL, params=params, headers=headers) as resp:
            if resp.status != 200:
                logger.error("Failed to fetch chatrooms: %s", resp.status)
                return [], None
            data = await resp.json(content_type=None)
    else:
        payload = {"fromDate": from_date, "locale": "en"}
        async with session.post(MORE_CHATROOMS_URL, json=payload, headers=headers) as resp:
            if resp.status != 200:
                logger.error("Failed to fetch more chatrooms: %s", resp.status)
                return [], None
            data = await resp.json(content_type=None)
    return data.get("rooms", []), data.get("next")


async def _send_message(session: aiohttp.ClientSession, token: str,
                        chatroom_id: str, message: str) -> bool:
    headers = {**_HEADERS, "meeff-access-token": token}
    payload = {"chatRoomId": chatroom_id, "message": message, "locale": "en"}
    async with session.post(SEND_MESSAGE_URL, json=payload, headers=headers) as resp:
        if resp.status != 200:
            logger.error("Failed to send message to chatroom %s: %s", chatroom_id, resp.status)
            return False
        return True


async def _handle_chatroom(session: aiohttp.ClientSession, token: str,
                            chatroom: dict, messages: list[str]) -> bool:
    """Send all messages to one chatroom, in order. True only if every message was sent."""
    chatroom_id = chatroom["_id"]
    success = True
    # Sequential on purpose: several messages to one chatroom must arrive in the order given.
    for msg in messages:
        if not await _send_message(session, token, chatroom_id, msg.strip()):
            success = False
    return success


async def send_message_to_everyone(token: str, messages,
                                   status_message=None, bot=None, chat_id=None) -> int:
    """Send messages to all chatrooms. Returns the number of chatrooms messaged."""
    if isinstance(messages, str):
        messages = [m.strip() for m in messages.split(",") if m.strip()]

    sent_count = 0
    total_chatrooms = 0
    from_date: str | None = None

    connector = aiohttp.TCPConnector(limit=30)
    async with aiohttp.ClientSession(connector=connector) as session:
        while True:
            rooms, next_from_date = await fetch_chatrooms(session, token, from_date)
            if not rooms:
                logger.info("No more chatrooms found.")
                break
            total_chatrooms += len(rooms)
            results = await asyncio.gather(*[
                _handle_chatroom(session, token, room, messages)
                for room in rooms
            ])
            sent_count += sum(results)

            if bot and chat_id and status_message:
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id,
                        message_id=status_message.message_id,
                        text=f"Chatrooms: {total_chatrooms} Messages sent: {sent_count}",
                    )
                except Exception:
                    pass

            logger.info("Sent messages to %s chatrooms.", len(rooms))
            if not next_from_date:
                break
            from_date = next_from_date

    logger.info("Finished chatroom send. Total: %s, sent: %s", total_chatrooms, sent_count)
    if bot and chat_id and status_message:
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=status_message.message_id,
                text=f"Finished sending messages. Total Chatrooms: {total_chatrooms}, Messages sent: {sent_count}",
            )
        except Exception:
            pass
    return sent_count


async def chatroom_command_handler(message, has_valid_access, get_current_account, get_tokens, user_states):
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
        await message.reply("No active account found. Please set an account before sending messages.")
        return
    parts = message.text.strip().split()
    if len(parts) < 2:
        await message.reply("Please provide a message to send. Usage: /chatroom <message>")
        return
    messages = [m.strip() for m in " ".join(parts[1:]).split(",") if m.strip()]
    state = user_states[user_id]
    state["pending_chatroom_message"] = messages
    msg_lines = "\n".join(f"<b>Message:</b> {html.escape(m)}" for m in messages)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="Current", callback_data="chatroom_current"),
            InlineKeyboardButton(text="All",     callback_data="chatroom_all"),
        ],
        [InlineKeyboardButton(text="Cancel", callback_data="chatroom_cancel")],
    ])
    await message.reply(
        f"How would you like to send your chatroom message?\n\n{msg_lines}",
        reply_markup=markup,
        parse_mode="HTML",
    )


async def handle_chatroom_callback(
    callback_query, state, bot, user_id,
    get_current_account, get_tokens, send_message_to_everyone_fn,
):
    data = callback_query.data

    if data == "chatroom_current":
        await callback_query.answer("Processing...")
        token = await get_current_account(user_id)
        tokens = await get_tokens(user_id)
        account_name = next((t["name"] for t in tokens if t["token"] == token), "Unknown")
        status_message = await callback_query.message.edit_text(
            f"<b>Account:</b> {html.escape(account_name)}\nMessages sending...", parse_mode="HTML"
        )
        messages = state.get("pending_chatroom_message", [])
        sent_count = await send_message_to_everyone_fn(
            token, messages, status_message=status_message, bot=bot, chat_id=user_id
        )
        await status_message.edit_text(
            f"<b>Account:</b> {html.escape(account_name)}\nMessages sent successfully ({sent_count}).",
            parse_mode="HTML",
        )
        state.pop("pending_chatroom_message", None)
        return True

    if data == "chatroom_all":
        await callback_query.answer()
        tokens = await get_tokens(user_id)
        acc_line = "<b>Accounts:</b> " + ", ".join(html.escape(t["name"]) for t in tokens)
        confirm_markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Confirm", callback_data="chatroom_confirm")],
            [InlineKeyboardButton(text="Cancel",  callback_data="chatroom_cancel")],
        ])
        await callback_query.message.edit_text(
            f"You chose to send the chatroom message to:\n{acc_line}\n\nPress Confirm to proceed.",
            reply_markup=confirm_markup,
            parse_mode="HTML",
        )
        state["chatroom_send_type"] = "chatroom_all"
        return True

    if data == "chatroom_confirm":
        await callback_query.answer("Processing...")
        messages = state.get("pending_chatroom_message", [])
        status_message = await callback_query.message.edit_text("Sending messages, please wait...")
        tokens = await get_tokens(user_id)
        if not tokens:
            await status_message.edit_text("No accounts found.")
            return True
        per_account_counts = []
        total_sent = 0
        for idx, token_info in enumerate(tokens):
            account_name = token_info.get("name", f"Account {idx + 1}")
            await status_message.edit_text(
                f"<b>Account:</b> {html.escape(account_name)}\nMessages sending...", parse_mode="HTML"
            )
            sent_count = await send_message_to_everyone_fn(
                token_info["token"], messages, status_message=status_message, bot=bot, chat_id=user_id
            )
            per_account_counts.append(sent_count)
            total_sent += sent_count
            await status_message.edit_text(
                f"<b>Account:</b> {html.escape(account_name)}\nMessages sent successfully ({sent_count}).",
                parse_mode="HTML",
            )
        summary_text = (
            f"Total Account: {len(tokens)}\n"
            f"Messages sent successfully ({total_sent}).\n"
            f"({' | '.join(str(x) for x in per_account_counts)})"
        )
        await status_message.edit_text(summary_text, parse_mode="HTML")
        state.pop("chatroom_send_type", None)
        state.pop("pending_chatroom_message", None)
        return True

    if data == "chatroom_cancel":
        await callback_query.answer("Cancelled.")
        state.pop("chatroom_send_type", None)
        state.pop("pending_chatroom_message", None)
        await callback_query.message.edit_text("Chatroom message sending cancelled.")
        return True

    return False
