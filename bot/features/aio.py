
import asyncio
import logging

from aiogram import types

from bot.core import meeff
from bot import ui
from bot.core.db import get_tokens, get_explore_location
from bot.features.blocklist import should_skip_blocked
from bot.features.lounge import send_lounge
from bot.features.chatroom import send_message_to_everyone
from bot.features.unsubscribe import unsubscribe_everyone
from bot.features.countries import should_include_user
from bot.core import net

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
    return f"{idx + 1}. {ui.esc(name)}: {status}"


def _overview(total_accounts: int, lines: list[str], suffix: str = "", head: str = "") -> str:
    parts = ([head] if head else []) + [f"<b>Total accounts:</b> {total_accounts}", "\n\n".join(lines)]
    if suffix:
        parts.append(suffix)
    return "\n\n".join(parts)


async def _run_aio_requests(user_id: int, bot, status_message_id: int) -> None:
    tokens = await get_tokens(user_id)
    total_added = 0
    account_lines: list[str] = []

    if not tokens:
        await ui.safe_edit(
            bot,
            chat_id=user_id, message_id=status_message_id,
            text=ui.warning("No accounts found", "Add an account first."),
            reply_markup=aio_markup,
        )
        return

    async def _refresh_status(suffix: str = "") -> None:
        text = _overview(len(tokens), account_lines, suffix)
        await ui.safe_edit(
            bot,
            chat_id=user_id, message_id=status_message_id,
            text=text, reply_markup=_aio_processing_markup,
        )

    async with net.new_session() as session:
        for idx, token_info in enumerate(tokens):
            token = token_info["token"]
            name = token_info.get("name", ui.default_account_name(idx))
            acc_added = 0
            account_lines.append(_account_line(idx, name, "0 added"))
            await _refresh_status(ui.status_header("running"))

            last_swiped: list[str] = []
            while True:
                await asyncio.sleep(0)

                headers = meeff.headers(token)
                users = []
                try:
                    location = await get_explore_location(user_id)
                    if not location:
                        await ui.safe_edit(
                            bot,
                            chat_id=user_id,
                            message_id=status_message_id,
                            text=ui.NO_LOCATION,
                        )
                        return
                    result = await meeff.explore(session, token, location, last_swiped)
                    if result.status == 429 or result.error_code == "RequestExceeded":
                        account_lines[-1] = _account_line(idx, name, f"{acc_added} added{ui.tag(ui.TAG_QUOTA)}")
                        await _refresh_status(ui.status_header("running"))
                        break
                    if result.error_code == "AuthRequired":
                        account_lines[-1] = _account_line(idx, name, f"{acc_added} added{ui.tag(ui.TAG_LOGGED_OUT)}")
                        await _refresh_status(ui.status_header("running"))
                        break
                    users = result.users
                    if result.status == 200 and not users:
                        account_lines[-1] = _account_line(idx, name, f"{acc_added} added{ui.tag(ui.TAG_NO_MORE)}")
                        await _refresh_status(ui.status_header("running"))
                        break
                except Exception as e:
                    logger.warning("AIO fetch_users error: %s", e)
                    break

                if not users:
                    break
                last_swiped = [u["_id"] for u in users]

                limit_hit = False
                for user in users:
                    await asyncio.sleep(0)
                    if await should_skip_blocked(user_id, user["_id"]):
                        continue
                    if not await should_include_user(user_id, user):
                        continue
                    try:
                        _, data = await meeff.like(session, headers, user["_id"])
                    except Exception:
                        continue
                    if data.get("errorCode") == "LikeExceeded":
                        account_lines[-1] = _account_line(
                            idx, name, f"{acc_added} added{ui.tag(ui.TAG_QUOTA)}"
                        )
                        limit_hit = True
                        break
                    acc_added += 1
                    total_added += 1
                    account_lines[-1] = _account_line(idx, name, f"{acc_added} added")
                    await _refresh_status(f"<b>Total added:</b> {total_added}")
                    await asyncio.sleep(2)

                if limit_hit:
                    break

    await ui.safe_edit(
        bot,
        chat_id=user_id, message_id=status_message_id,
        text=_overview(len(tokens), account_lines, f"<b>Total added:</b> {total_added}",
                       head=ui.status_header("done")),
        reply_markup=aio_markup,
    )


async def _run_for_all(user_id: int, bot, status_message_id: int, action_fn) -> None:
    tokens = await get_tokens(user_id)
    lines: list[str] = []

    async def _refresh(suffix: str = "") -> None:
        text = _overview(len(tokens), lines, suffix)
        await ui.safe_edit(
            bot,
            chat_id=user_id, message_id=status_message_id, text=text
        )

    for idx, token_info in enumerate(tokens):
        token = token_info["token"]
        name = token_info.get("name", ui.default_account_name(idx))
        lines.append(_account_line(idx, name, "⏳ Sending"))
        await _refresh()
        await action_fn(token, "hi", bot=bot, chat_id=user_id)
        lines[-1] = _account_line(idx, name, "✅ Done")
        await _refresh()

    await ui.safe_edit(
        bot,
        chat_id=user_id, message_id=status_message_id,
        text=_overview(len(tokens), lines, head=ui.status_header("done")),
        reply_markup=aio_markup,
    )


async def _run_skip_all(user_id: int, bot, status_message_id: int) -> None:
    tokens = await get_tokens(user_id)
    lines: list[str] = []

    async def _refresh() -> None:
        await ui.safe_edit(
            bot,
            chat_id=user_id, message_id=status_message_id,
            text=_overview(len(tokens), lines),
        )

    for idx, token_info in enumerate(tokens):
        token = token_info["token"]
        name = token_info.get("name", ui.default_account_name(idx))
        lines.append(_account_line(idx, name, "⏳ Unsubscribing"))
        await _refresh()
        await unsubscribe_everyone(token, bot=bot, chat_id=user_id)
        lines[-1] = _account_line(idx, name, "✅ Done")
        await _refresh()

    await ui.safe_edit(
        bot,
        chat_id=user_id, message_id=status_message_id,
        text=_overview(len(tokens), lines, head=ui.status_header("done")),
        reply_markup=aio_markup,
    )


async def aio_callback_handler(callback_query: types.CallbackQuery) -> None:
    user_id = callback_query.from_user.id
    bot = callback_query.bot
    data = callback_query.data

    if data == "aio_start_requests":
        await callback_query.message.edit_text(
            ui.status_header("running"), reply_markup=_aio_processing_markup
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
                f"{ui.status_header('stopped')}\n\n{_AIO_PANEL}",
                reply_markup=aio_markup,
            )
            await callback_query.answer("Requests stopped.")
        else:
            await callback_query.answer(ui.NOT_RUNNING)

    elif data == "aio_hi_lounge":
        await callback_query.message.edit_text(ui.working("Sending Hi to the lounge"))
        await callback_query.answer()
        await _run_for_all(user_id, bot, callback_query.message.message_id, send_lounge)

    elif data == "aio_hi_chatroom":
        await callback_query.message.edit_text(ui.working("Sending Hi to chatrooms"))
        await callback_query.answer()
        await _run_for_all(user_id, bot, callback_query.message.message_id, send_message_to_everyone)

    elif data == "aio_skip_confirm":
        await callback_query.message.edit_text(
            ui.warning("Skip all chatrooms?", "This unsubscribes every account from every chatroom."),
            reply_markup=ui.keyboard(
                [ui.button(ui.BTN_CONFIRM, "aio_skip"), ui.button(ui.BTN_CANCEL, "aio_cancel")]
            ),
        )
        await callback_query.answer()

    elif data == "aio_skip":
        await callback_query.message.edit_text(ui.working("Unsubscribing from all chatrooms"))
        await callback_query.answer()
        await _run_skip_all(user_id, bot, callback_query.message.message_id)

    elif data == "aio_cancel":
        await callback_query.message.edit_text(
            _AIO_PANEL, reply_markup=aio_markup
        )
        await callback_query.answer(ui.CANCELLED)
