"""
lounge.py — Send messages to everyone in the Meeff lounge.
"""

import asyncio
import logging

import aiohttp

import ui
from chatroom import send_chat_message
from net import API_HEADERS
from flow import Flow, handle_scope_callback

logger = logging.getLogger(__name__)

LOUNGE_URL = "https://api.meeff.com/lounge/dashboard/v1"
OPEN_CHATROOM_URL = "https://api.meeff.com/chatroom/open/v2"


async def _fetch_lounge_users(session: aiohttp.ClientSession, token: str) -> list:
    headers = {**API_HEADERS, "meeff-access-token": token}
    async with session.get(LOUNGE_URL, params={"locale": "en"}, headers=headers) as resp:
        if resp.status != 200:
            logger.error("Failed to fetch lounge users: %s", resp.status)
            return []
        return (await resp.json(content_type=None)).get("both", [])


async def _open_chatroom(session: aiohttp.ClientSession, token: str, waiting_room_id: str) -> str | None:
    headers = {**API_HEADERS, "meeff-access-token": token}
    payload = {"waitingRoomId": waiting_room_id, "locale": "en"}
    async with session.post(OPEN_CHATROOM_URL, json=payload, headers=headers) as resp:
        if resp.status not in (200,):
            logger.error("Failed to open chatroom for %s: %s", waiting_room_id, resp.status)
            return None
        return (await resp.json(content_type=None)).get("chatRoom", {}).get("_id")


async def _handle_lounge_user(session: aiohttp.ClientSession, token: str,
                               user: dict, messages: list[str]) -> bool:
    user_id = user["user"]["_id"]
    chatroom_id = await _open_chatroom(session, token, user_id)
    if not chatroom_id:
        return False
    for msg in messages:
        await send_chat_message(session, token, chatroom_id, msg)
    logger.info("Sent messages to %s in chatroom %s",
                user["user"].get("name", "Unknown"), chatroom_id)
    return True


async def send_lounge(token: str, messages="hi",
                      status_message=None, bot=None, chat_id=None, label: str | None = None) -> int:
    """Send messages to all lounge users. Returns the number of chatrooms messaged.

    `label` (usually the account name) is shown above the live progress counters.
    """
    if isinstance(messages, str):
        messages = [m.strip() for m in messages.split(",") if m.strip()]

    sent_count = 0
    total_users = 0

    async with aiohttp.ClientSession() as session:
        while True:
            users = await _fetch_lounge_users(session, token)
            if not users:
                logger.info("No users found in the lounge.")
                break
            total_users += len(users)
            results = await asyncio.gather(*[
                _handle_lounge_user(session, token, user, messages)
                for user in users
            ])
            batch_sent = sum(results)
            sent_count += batch_sent

            if bot and chat_id and status_message:
                await ui.safe_edit(
                    bot,
                    chat_id=chat_id,
                    message_id=status_message.message_id,
                    text=ui.progress_text(label, [
                        ("Lounge users", total_users), ("Messages sent", sent_count),
                    ]),
                    parse_mode="HTML",
                )

            # Stop when every user in the batch was unreachable
            if batch_sent == 0:
                logger.info("All users in the lounge are unreachable.")
                break

    logger.info("Finished lounge. Total users: %s, messages sent: %s", total_users, sent_count)
    return sent_count


async def lounge_command_handler(message, has_valid_access, get_current_account, user_states):
    user_id = message.chat.id
    if not has_valid_access(user_id):
        await message.reply(ui.NOT_AUTHORIZED)
        return
    token = await get_current_account(user_id)
    if not token:
        await message.reply(ui.NO_ACTIVE_ACCOUNT)
        return
    parts = message.text.strip().split()
    if len(parts) < 2:
        await message.reply("Please provide a message to send.\n" + ui.usage("lounge", "message"))
        return
    messages = [m.strip() for m in " ".join(parts[1:]).split(",") if m.strip()]
    state = user_states[user_id]
    state["pending_lounge_message"] = messages
    msg_lines = "\n".join(f"<b>Message:</b> {ui.esc(m)}" for m in messages)
    await message.reply(
        f"How would you like to send your lounge message?\n\n{msg_lines}",
        reply_markup=ui.scope_markup("lounge"),
        parse_mode="HTML",
    )


LOUNGE_FLOW = Flow("lounge", "Sending messages…", "Messages sent", "send the lounge message", "Lounge message", "pending_lounge_message")


async def handle_lounge_callback(
    callback_query, state, bot, user_id,
    get_current_account, get_tokens, send_lounge_fn,
):
    return await handle_scope_callback(
        LOUNGE_FLOW, callback_query, state, bot, user_id, get_current_account, get_tokens, send_lounge_fn
    )
