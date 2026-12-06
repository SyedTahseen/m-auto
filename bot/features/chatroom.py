
import asyncio
import logging

import aiohttp

from bot import ui
from bot.core import meeff
from bot.flow import Flow, handle_scope_callback
from bot.core import net

logger = logging.getLogger(__name__)


async def fetch_chatrooms(session: aiohttp.ClientSession, token: str,
                          from_date: str | None = None) -> tuple[list, str | None]:
    headers = meeff.headers(token, json_body=from_date is not None)
    if from_date is None:
        params = {"locale": "en"}
        async with session.get(meeff.CHATROOM_URL, params=params, headers=headers) as resp:
            if resp.status != 200:
                logger.error("Failed to fetch chatrooms: %s", resp.status)
                return [], None
            data = await resp.json(content_type=None)
    else:
        payload = {"fromDate": from_date, "locale": "en"}
        async with session.post(meeff.MORE_CHATROOMS_URL, json=payload, headers=headers) as resp:
            if resp.status != 200:
                logger.error("Failed to fetch more chatrooms: %s", resp.status)
                return [], None
            data = await resp.json(content_type=None)
    rooms = data.get("rooms") or []
    cursor = rooms[-1].get("lastModified") if rooms else None
    return rooms, cursor


async def iter_chatroom_pages(session: aiohttp.ClientSession, token: str):
    seen: set[str] = set()
    from_date: str | None = None
    while True:
        rooms, cursor = await fetch_chatrooms(session, token, from_date)
        fresh = [room for room in rooms if room["_id"] not in seen]
        if not fresh:
            return
        seen.update(room["_id"] for room in fresh)
        yield fresh
        if not cursor or cursor == from_date:
            return
        from_date = cursor


async def send_chat_message(session: aiohttp.ClientSession, token: str,
                        chatroom_id: str, message: str) -> bool:
    headers = meeff.headers(token)
    payload = {"chatRoomId": chatroom_id, "message": message, "locale": "en"}
    async with session.post(meeff.SEND_MESSAGE_URL, json=payload, headers=headers) as resp:
        if resp.status != 200:
            logger.error("Failed to send message to chatroom %s: %s", chatroom_id, resp.status)
            return False
        return True


async def _handle_chatroom(session: aiohttp.ClientSession, token: str,
                            chatroom: dict, messages: list[str]) -> bool:
    chatroom_id = chatroom["_id"]
    success = True
    for msg in messages:
        if not await send_chat_message(session, token, chatroom_id, msg.strip()):
            success = False
    return success


async def send_message_to_everyone(token: str, messages,
                                   status_message=None, bot=None, chat_id=None, label: str | None = None) -> int:
    if isinstance(messages, str):
        messages = [m.strip() for m in messages.split(",") if m.strip()]

    sent_count = 0
    total_chatrooms = 0

    async with net.new_session(limit=30) as session:
        async for rooms in iter_chatroom_pages(session, token):
            total_chatrooms += len(rooms)
            results = await asyncio.gather(*[
                _handle_chatroom(session, token, room, messages)
                for room in rooms
            ])
            sent_count += sum(results)

            if bot and chat_id and status_message:
                await ui.safe_edit(
                    bot,
                    chat_id=chat_id,
                    message_id=status_message.message_id,
                    text=ui.progress_text(label, [
                        ("Chatrooms", total_chatrooms), ("Messages sent", sent_count),
                    ]),
                )

            logger.info("Sent messages to %s chatrooms.", len(rooms))

    logger.info("Finished chatroom send. Total: %s, sent: %s", total_chatrooms, sent_count)
    if bot and chat_id and status_message:
        await ui.safe_edit(
            bot,
            chat_id=chat_id,
            message_id=status_message.message_id,
            text=ui.progress_text(label, [
                ("Chatrooms", total_chatrooms), ("Messages sent", sent_count),
            ]),
        )
    return sent_count


async def chatroom_command_handler(message, has_valid_access, get_current_account, get_tokens, user_states):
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
    parts = message.text.strip().split()
    if len(parts) < 2:
        await message.reply(ui.message_required("chatroom"))
        return
    messages = [m.strip() for m in " ".join(parts[1:]).split(",") if m.strip()]
    state = user_states[user_id]
    state["pending_chatroom_message"] = messages
    await message.reply(ui.scope_prompt("Chatroom message", messages), reply_markup=ui.scope_markup("chatroom"))


CHATROOM_FLOW = Flow("chatroom", "Sending messages", "Messages sent", "send the chatroom message", "Chatroom message", "pending_chatroom_message")


async def handle_chatroom_callback(
    callback_query, state, bot, user_id,
    get_current_account, get_tokens, send_message_to_everyone_fn,
):
    return await handle_scope_callback(
        CHATROOM_FLOW, callback_query, state, bot, user_id, get_current_account, get_tokens, send_message_to_everyone_fn
    )
