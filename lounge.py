"""
lounge.py — Send messages to everyone in the Meeff lounge.
"""

import asyncio
import logging

import aiohttp

import ui

logger = logging.getLogger(__name__)

LOUNGE_URL = "https://api.meeff.com/lounge/dashboard/v1"
OPEN_CHATROOM_URL = "https://api.meeff.com/chatroom/open/v2"
SEND_MESSAGE_URL = "https://api.meeff.com/chat/send/v2"
_HEADERS = {
    "User-Agent": "okhttp/4.12.0",
    "Accept-Encoding": "gzip",
    "content-type": "application/json; charset=utf-8",
}


async def _fetch_lounge_users(session: aiohttp.ClientSession, token: str) -> list:
    headers = {**_HEADERS, "meeff-access-token": token}
    async with session.get(LOUNGE_URL, params={"locale": "en"}, headers=headers) as resp:
        if resp.status != 200:
            logger.error("Failed to fetch lounge users: %s", resp.status)
            return []
        return (await resp.json(content_type=None)).get("both", [])


async def _open_chatroom(session: aiohttp.ClientSession, token: str, waiting_room_id: str) -> str | None:
    headers = {**_HEADERS, "meeff-access-token": token}
    payload = {"waitingRoomId": waiting_room_id, "locale": "en"}
    async with session.post(OPEN_CHATROOM_URL, json=payload, headers=headers) as resp:
        if resp.status not in (200,):
            logger.error("Failed to open chatroom for %s: %s", waiting_room_id, resp.status)
            return None
        return (await resp.json(content_type=None)).get("chatRoom", {}).get("_id")


async def _send_message(session: aiohttp.ClientSession, token: str,
                        chatroom_id: str, message: str) -> bool:
    headers = {**_HEADERS, "meeff-access-token": token}
    payload = {"chatRoomId": chatroom_id, "message": message, "locale": "en"}
    async with session.post(SEND_MESSAGE_URL, json=payload, headers=headers) as resp:
        if resp.status != 200:
            logger.error("Failed to send message to chatroom %s: %s", chatroom_id, resp.status)
            return False
        return True


async def _handle_lounge_user(session: aiohttp.ClientSession, token: str,
                               user: dict, messages: list[str]) -> bool:
    user_id = user["user"]["_id"]
    chatroom_id = await _open_chatroom(session, token, user_id)
    if not chatroom_id:
        return False
    for msg in messages:
        await _send_message(session, token, chatroom_id, msg)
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
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id,
                        message_id=status_message.message_id,
                        text=ui.progress_text(label, [
                            ("Lounge users", total_users), ("Messages sent", sent_count),
                        ]),
                        parse_mode="HTML",
                    )
                except Exception:
                    pass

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


async def handle_lounge_callback(
    callback_query, state, bot, user_id,
    get_current_account, get_tokens, send_lounge_fn,
):
    data = callback_query.data

    if data == "lounge_current":
        await callback_query.answer(ui.PROCESSING)
        token = await get_current_account(user_id)
        tokens = await get_tokens(user_id)
        account_name = next((t["name"] for t in tokens if t["token"] == token), "Unknown")
        status_message = await callback_query.message.edit_text(
            ui.account_status(account_name, "Sending messages…"), parse_mode="HTML"
        )
        messages = state.get("pending_lounge_message", [])
        sent_count = await send_lounge_fn(
            token, messages, status_message=status_message, bot=bot, chat_id=user_id,
            label=account_name,
        ) or 0
        await status_message.edit_text(
            ui.account_status(account_name, f"Messages sent: {sent_count}"), parse_mode="HTML"
        )
        state.pop("pending_lounge_message", None)
        return True

    if data == "lounge_all":
        await callback_query.answer()
        tokens = await get_tokens(user_id)
        await callback_query.message.edit_text(
            ui.confirm_all_text("send the lounge message", [t["name"] for t in tokens]),
            reply_markup=ui.confirm_markup("lounge"),
            parse_mode="HTML",
        )
        state["lounge_send_type"] = "lounge_all"
        return True

    if data == "lounge_confirm":
        await callback_query.answer(ui.PROCESSING)
        messages = state.get("pending_lounge_message", [])
        status_message = await callback_query.message.edit_text("Sending messages…")
        tokens = await get_tokens(user_id)
        if not tokens:
            await status_message.edit_text(ui.NO_ACCOUNTS)
            return True
        per_account_counts = []
        total_sent = 0
        for idx, token_info in enumerate(tokens):
            account_name = token_info.get("name", f"Account {idx + 1}")
            await status_message.edit_text(
                ui.account_status(account_name, "Sending messages…"), parse_mode="HTML"
            )
            sent_count = await send_lounge_fn(
                token_info["token"], messages, status_message=status_message, bot=bot,
                chat_id=user_id, label=account_name,
            ) or 0
            per_account_counts.append(sent_count)
            total_sent += sent_count
            await status_message.edit_text(
                ui.account_status(account_name, f"Messages sent: {sent_count}"), parse_mode="HTML"
            )
        await status_message.edit_text(
            ui.multi_summary(len(tokens), f"Messages sent: {total_sent}", per_account_counts),
            parse_mode="HTML",
        )
        state.pop("lounge_send_type", None)
        state.pop("pending_lounge_message", None)
        return True

    if data == "lounge_cancel":
        await callback_query.answer(ui.CANCELLED)
        state.pop("lounge_send_type", None)
        state.pop("pending_lounge_message", None)
        await callback_query.message.edit_text(ui.cancelled("Lounge message"))
        return True

    return False
