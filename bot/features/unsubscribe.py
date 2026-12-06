
import asyncio
import logging

import aiohttp

from bot import ui
from bot.flow import Flow, handle_scope_callback
from bot.features.chatroom import iter_chatroom_pages
from bot.core import meeff
from bot.core import net

logger = logging.getLogger(__name__)


async def _unsubscribe_chatroom(session: aiohttp.ClientSession, token: str,
                                chatroom_id: str) -> bool:
    headers = meeff.headers(token)
    payload = {"chatRoomId": chatroom_id, "locale": "en"}
    async with session.post(meeff.UNSUBSCRIBE_URL, json=payload, headers=headers) as resp:
        if resp.status != 200:
            logger.error("Failed to unsubscribe chatroom %s: %s", chatroom_id, resp.status)
            return False
        return True


async def unsubscribe_everyone(token: str, status_message=None,
                               bot=None, chat_id=None, label: str | None = None) -> int:
    total_unsubscribed = 0

    async with net.new_session(limit=30) as session:
        async for rooms in iter_chatroom_pages(session, token):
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
                )

            logger.info("Unsubscribed %s chatrooms.", len(rooms))

    logger.info("Finished unsubscribing. Total: %s", total_unsubscribed)
    if bot and chat_id and status_message:
        await ui.safe_edit(
            bot,
            chat_id=chat_id,
            message_id=status_message.message_id,
            text=ui.progress_text(label, [("Unsubscribed", total_unsubscribed)]),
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
    await message.reply(ui.scope_prompt("Unsubscribe from chatrooms"), reply_markup=ui.scope_markup("unsubscribe"))


UNSUBSCRIBE_FLOW = Flow("unsubscribe", "Unsubscribing", "Unsubscribed", "unsubscribe from all chatrooms", "Unsubscribe")


async def handle_unsubscribe_callback(
    callback_query, state, bot, user_id,
    get_current_account, get_tokens, unsubscribe_everyone_fn,
):
    return await handle_scope_callback(
        UNSUBSCRIBE_FLOW, callback_query, state, bot, user_id, get_current_account, get_tokens, unsubscribe_everyone_fn
    )
