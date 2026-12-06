
import logging

from aiogram import types
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from bot.core import db
from bot import ui

logger = logging.getLogger(__name__)

BLOCKLIST_MARKUP = InlineKeyboardMarkup(inline_keyboard=[
    [
        InlineKeyboardButton(text="Enable", callback_data="blocklist_on"),
        InlineKeyboardButton(text="Disable", callback_data="blocklist_off"),
        InlineKeyboardButton(text="Clear Temp", callback_data="blocklist_clear"),
    ],
    [InlineKeyboardButton(text=ui.BTN_BACK, callback_data="back_to_menu")],
])


async def should_skip_blocked(user_id, target_id: str) -> bool:
    return await db.check_blocklist(user_id, target_id)


async def is_user_blocked(user_id, target_id: str) -> bool:
    return await db.is_blocked(user_id, target_id)


async def is_blocklist_active(user_id) -> bool:
    return await db.get_blocklist_active(user_id)


async def add_to_temporary_blocklist(user_id, user_to_block: str) -> None:
    await db.add_to_blocklist(user_id, user_to_block, "temporary")


async def add_to_permanent_blocklist(user_id, user_to_block: str) -> None:
    await db.add_to_blocklist(user_id, user_to_block, "permanent")


async def clear_temporary_blocklist(user_id) -> None:
    await db.clear_temporary_blocklist(user_id)


async def set_blocklist_active(user_id, active: bool) -> None:
    await db.set_blocklist_active(user_id, active)


def _blocklist_text(active: bool, permanent: int, temporary: int) -> str:
    return ui.status_panel(
        "Blocklist",
        [ui.kv("Permanent blocks", permanent), ui.kv("Temporary blocks", temporary)],
        "Temporary blocks are cleared between sessions. Permanent blocks persist.",
        enabled=active,
    )


async def _panel_text(user_id) -> str:
    active = await db.get_blocklist_active(user_id)
    permanent, temporary = await db.blocklist_counts(user_id)
    return _blocklist_text(active, permanent, temporary)


async def _send_blocklist_ui(target, edit: bool = True) -> None:
    if isinstance(target, types.CallbackQuery):
        user_id = target.from_user.id
    else:
        user_id = target.chat.id

    text = await _panel_text(user_id)

    if isinstance(target, types.CallbackQuery):
        await target.message.edit_text(text, reply_markup=BLOCKLIST_MARKUP)
        await target.answer()
    elif edit and hasattr(target, "edit_text"):
        await target.edit_text(text, reply_markup=BLOCKLIST_MARKUP)
    else:
        await target.answer(text, reply_markup=BLOCKLIST_MARKUP)


async def blocklist_command(message_or_callback, edit: bool = True) -> None:
    await _send_blocklist_ui(message_or_callback, edit=edit)


async def handle_blocklist_callback(callback_query: types.CallbackQuery) -> bool:
    data = callback_query.data
    user_id = callback_query.from_user.id

    if data == "blocklist_on":
        await set_blocklist_active(user_id, True)
        await callback_query.answer("Blocklist turned on.")
    elif data == "blocklist_off":
        await set_blocklist_active(user_id, False)
        await callback_query.answer("Blocklist turned off.")
    elif data == "blocklist_clear":
        await clear_temporary_blocklist(user_id)
        await callback_query.answer("Temporary blocks cleared.")
    else:
        return False

    try:
        await callback_query.message.edit_text(
            await _panel_text(user_id),
            reply_markup=BLOCKLIST_MARKUP,
        )
    except Exception as e:
        if "message is not modified" not in str(e):
            raise
    return True
