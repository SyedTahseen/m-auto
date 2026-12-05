"""
unsubscribe.py — Unsubscribe from all chatrooms.
"""

import asyncio
import logging

import aiohttp

import ui
from flow import Flow, handle_scope_callback
from chatroom import fetch_chatrooms
from net import API_HEADERS

logger = logging.getLogger(__name__)

UNSUBSCRIBE_URL = "https://api.meeff.com/chatroom/unsubscribe/v1"


async def _unsubscribe_chatroom(session: aiohttp.ClientSession, token: str,
                                chatroom_id: str) -> bool:
    headers = {**API_HEADERS, "meeff-access-token": token}
    payload = {"chatRoomId": chatroom_id, "locale": "en"}
    async with session.post(UNSUBSCRIBE_URL, json=payload, headers=headers) as resp:
        if resp.status != 200:
            logger.error("Failed to unsubscribe chatroom %s: %s", chatroom_id, resp.status)
            return False
        return True


async def unsubscribe_everyone(token: str, status_message=None,
                               bot=None, chat_id=None, label: str | None = None) -> int:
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
                await ui.safe_edit(
                    bot,
                    chat_id=chat_id,
                    message_id=status_message.message_id,
                    text=ui.progress_text(label, [("Unsubscribed", total_unsubscribed)]),
                    parse_mode="HTML",
                )

            logger.info("Unsubscribed %s chatrooms.", len(rooms))
            if not next_from_date:
                break
            from_date = next_from_date

    logger.info("Finished unsubscribing. Total: %s", total_unsubscribed)
    if bot and chat_id and status_message:
        await ui.safe_edit(
            bot,
            chat_id=chat_id,
            message_id=status_message.message_id,
            text=ui.progress_text(label, [("Unsubscribed", total_unsubscribed)]),
            parse_mode="HTML",
        )
    return total_unsubscribed


async def unsubscribe_command_handler(message, has_valid_access, get_current_account,
                                      get_tokens, user_states):
    user_id = message.chat.id
    if not has_valid_access(user_id):
        await message.reply(ui.NOT_AUTHORIZED)
        return
    tokens = await get_tokens(user_id)
    if not tokens:
        await message.reply(ui.NO_ACCOUNTS)
        return
    token = await get_current_account(user_id)
    if not token:
        await message.reply(ui.NO_ACTIVE_ACCOUNT)
        return
    await message.reply("How would you like to unsubscribe from chatrooms?",
                        reply_markup=ui.scope_markup("unsubscribe"))


UNSUBSCRIBE_FLOW = Flow("unsubscribe", "Unsubscribing…", "Unsubscribed", "unsubscribe from all chatrooms", "Unsubscribe")


async def handle_unsubscribe_callback(
    callback_query, state, bot, user_id,
    get_current_account, get_tokens, unsubscribe_everyone_fn,
):
    return await handle_scope_callback(
        UNSUBSCRIBE_FLOW, callback_query, state, bot, user_id, get_current_account, get_tokens, unsubscribe_everyone_fn
    )
