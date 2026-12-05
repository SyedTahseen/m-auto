"""
blocklist.py — Per-user blocklist management (permanent + temporary).

Storage lives in db.py (one indexed row per blocked ID), so every check here is O(1)
no matter how large a blocklist grows.
"""

import logging

from aiogram import types
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

import db
import ui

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
    """Return True if `target_id` must be skipped.

    Blocklist OFF: skip IDs already on either list.
    Blocklist ON:  also record the ID as temporary, so it is only ever processed once.
    """
    return await db.check_blocklist(user_id, target_id)


async def is_user_blocked(user_id, target_id: str) -> bool:
    """Read-only membership check against permanent + temporary lists (records nothing)."""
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
    status_label = "ON" if active else "OFF"
    return (
        f"<b>Blocklist</b>\n\n"
        f"Status: <b>{status_label}</b>\n"
        f"Permanent blocks: <b>{permanent}</b>\n"
        f"Temporary blocks: <b>{temporary}</b>\n\n"
        f"<i>Temporary blocks are cleared between sessions.\n"
        f"Permanent blocks persist forever.</i>"
    )


async def _panel_text(user_id) -> str:
    active = await db.get_blocklist_active(user_id)
    permanent, temporary = await db.blocklist_counts(user_id)
    return _blocklist_text(active, permanent, temporary)


async def _send_blocklist_ui(target, edit: bool = True) -> None:
    """Render the blocklist panel to a message or callback."""
    if isinstance(target, types.CallbackQuery):
        user_id = target.from_user.id
    else:
        user_id = target.chat.id

    text = await _panel_text(user_id)

    if isinstance(target, types.CallbackQuery):
        await target.message.edit_text(text, reply_markup=BLOCKLIST_MARKUP, parse_mode="HTML")
        await target.answer()
    elif edit and hasattr(target, "edit_text"):
        await target.edit_text(text, reply_markup=BLOCKLIST_MARKUP, parse_mode="HTML")
    else:
        await target.answer(text, reply_markup=BLOCKLIST_MARKUP, parse_mode="HTML")


async def blocklist_command(message_or_callback, edit: bool = True) -> None:
    await _send_blocklist_ui(message_or_callback, edit=edit)


async def handle_blocklist_callback(callback_query: types.CallbackQuery) -> bool:
    """Return True if handled."""
    data = callback_query.data
    user_id = callback_query.from_user.id

    if data == "blocklist_on":
        await set_blocklist_active(user_id, True)
        await callback_query.answer("Blocklist is now ON.")
    elif data == "blocklist_off":
        await set_blocklist_active(user_id, False)
        await callback_query.answer("Blocklist is now OFF.")
    elif data == "blocklist_clear":
        await clear_temporary_blocklist(user_id)
        await callback_query.answer("Temporary blocklist cleared.")
    else:
        return False

    try:
        await callback_query.message.edit_text(
            await _panel_text(user_id),
            reply_markup=BLOCKLIST_MARKUP,
            parse_mode="HTML",
        )
    except Exception as e:
        # Pressing a button that doesn't change the panel is harmless.
        if "message is not modified" not in str(e):
            raise
    return True
