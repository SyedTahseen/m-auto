
import logging
import re
import time

from aiogram import types
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from bot import ui
from bot.core.db import get_country_filter, save_country_filter

logger = logging.getLogger(__name__)

ADD_TIMEOUT = 300

_adding: dict[int, tuple[int, float]] = {}


def _extract_nat_code(user: dict) -> str | None:
    nat = user.get("nationalityCode") or user.get("locale")
    if not nat:
        return None
    nat = nat.strip().upper()

    if "-" in nat:
        nat = nat.split("-")[-1]
    return nat if len(nat) == 2 else None


async def should_include_user(user_id: int, user: dict) -> bool:
    doc = await get_country_filter(user_id)

    if not doc.get("enabled", True):
        return True

    codes = set(doc.get("codes", []))
    if not codes:
        return True

    nat_code = _extract_nat_code(user)

    if doc.get("mode", "exclude") == "exclude":
        return not (nat_code and nat_code in codes)
    else:
        return bool(nat_code and nat_code in codes)


def parse_country_codes(text: str) -> tuple[list[str], list[str]]:
    valid, invalid = [], []
    for raw in re.split(r"[\s,]+", text or ""):
        code = raw.strip().upper()
        if not code:
            continue
        target = valid if re.fullmatch(r"[A-Z]{2}", code) else invalid
        if code not in target:
            target.append(code)
    return valid, invalid


async def toggle_country_codes(user_id: int, codes: list) -> tuple[list, list]:
    doc = await get_country_filter(user_id)
    existing = set(doc.get("codes", []))
    added, removed = [], []

    for raw in codes:
        code = raw.strip().upper()
        if not code:
            continue
        if code in existing:
            existing.discard(code)
            removed.append(code)
        else:
            existing.add(code)
            added.append(code)

    doc["codes"] = sorted(existing)
    await save_country_filter(user_id, doc)
    return added, removed


def _build_keyboard(user_id: int, doc: dict) -> InlineKeyboardMarkup:
    enabled = doc.get("enabled", True)
    mode = doc.get("mode", "exclude")
    return ui.keyboard(
        [ui.button("Add Countries", f"ctry_add:{user_id}")],
        [
            ui.button("Disable" if enabled else "Enable", f"ctry_toggle_enabled:{user_id}"),
            ui.button("Switch to Exclude" if mode == "include" else "Switch to Include", f"ctry_toggle_mode:{user_id}"),
        ],
        [ui.button("Clear All", f"ctry_clear:{user_id}")],
        [ui.button(ui.BTN_BACK, "back_to_menu")],
    )


def _add_text(error: str = "") -> str:
    body = (
        "Send the country codes.\n\n"
        "<code>PK US GB</code>\n"
        "<code>PK, US, GB</code>\n\n"
        f"{ui.hint('Sending a code that is already listed removes it.')}"
    )
    text = ui.prompt("Country filter", "Add", body)
    return f"{error}\n\n{text}" if error else text


def _add_markup(user_id: int):
    return ui.keyboard([ui.button(ui.BTN_CANCEL, f"ctry_cancel:{user_id}")])


def _format_status(doc: dict) -> str:
    enabled = doc.get("enabled", True)
    mode = doc.get("mode", "exclude")
    codes = doc.get("codes", [])
    mode_word = "Include — only these countries" if mode == "include" else "Exclude — skip these countries"
    return ui.status_panel(
        "Country filter",
        [ui.kv("Mode", mode_word), ui.kv(f"Countries ({len(codes)})", ", ".join(codes) if codes else "none")],
        "Tap Add Countries, or send /countries PK US GB.",
        enabled=enabled,
    )


def _format_toggle_result(added: list, removed: list) -> str:
    lines = []
    if added:
        lines.append(ui.kv("Added", ", ".join(added)))
    if removed:
        lines.append(ui.kv("Removed", ", ".join(removed)))
    return "\n".join(lines) if lines else ui.info("No changes made")


def _format_invalid(invalid: list) -> str:
    return ui.warning(
        "Not valid country codes",
        f"{ui.esc(', '.join(invalid))}\n{ui.hint('Use 2-letter codes such as PK, US or GB.')}",
    )


async def countries_command_handler(message: types.Message) -> None:
    user_id = message.chat.id
    _adding.pop(user_id, None)
    args = message.text.strip().split(maxsplit=1)
    codes, invalid = parse_country_codes(args[1] if len(args) > 1 else "")

    if invalid and not codes:
        doc = await get_country_filter(user_id)
        await message.answer(
            f"{_format_invalid(invalid)}\n\n{_format_status(doc)}",
            reply_markup=_build_keyboard(user_id, doc),
        )
        return

    if not codes:
        doc = await get_country_filter(user_id)
        await message.answer(
            _format_status(doc),
            reply_markup=_build_keyboard(user_id, doc),
        )
        return

    added, removed = await toggle_country_codes(user_id, codes)
    doc = await get_country_filter(user_id)
    result_text = _format_toggle_result(added, removed)
    if invalid:
        result_text = f"{result_text}\n\n{_format_invalid(invalid)}"
    await message.answer(
        f"{result_text}\n\n{_format_status(doc)}",
        reply_markup=_build_keyboard(user_id, doc),
    )


async def countries_message_handler(message: types.Message) -> bool:
    user_id = message.chat.id
    pending = _adding.get(user_id)
    if not pending or not message.text or message.text.startswith("/"):
        return False
    panel_id, started = pending
    if time.monotonic() - started > ADD_TIMEOUT:
        _adding.pop(user_id, None)
        return False

    codes, invalid = parse_country_codes(message.text)
    if not codes:
        error = _format_invalid(invalid) if invalid else ui.warning("No countries", "Send at least one 2-letter code.")
        await ui.safe_edit(message.bot, message.chat.id, panel_id, _add_text(error), _add_markup(user_id))
        return True

    _adding.pop(user_id, None)
    added, removed = await toggle_country_codes(user_id, codes)
    doc = await get_country_filter(user_id)
    note = _format_toggle_result(added, removed)
    if invalid:
        note = f"{note}\n\n{_format_invalid(invalid)}"
    await ui.safe_edit(message.bot, message.chat.id, panel_id, f"{note}\n\n{_format_status(doc)}", _build_keyboard(user_id, doc))
    return True


async def handle_countries_callback(callback_query: types.CallbackQuery) -> bool:
    data = callback_query.data or ""
    prefixes = ("ctry_toggle_enabled:", "ctry_toggle_mode:", "ctry_clear:", "ctry_add:", "ctry_cancel:")
    if not any(data.startswith(p) for p in prefixes):
        return False

    try:
        owner_id = int(data.split(":", 1)[1])
    except (IndexError, ValueError):
        await callback_query.answer("Invalid request.")
        return True

    if callback_query.from_user.id != owner_id:
        await callback_query.answer("This filter belongs to another user.", show_alert=True)
        return True

    doc = await get_country_filter(owner_id)

    if data.startswith("ctry_add:"):
        _adding[owner_id] = (callback_query.message.message_id, time.monotonic())
        await callback_query.answer()
        await ui.safe_edit(
            callback_query.message.bot, callback_query.message.chat.id,
            callback_query.message.message_id, _add_text(), _add_markup(owner_id),
        )
        return True

    _adding.pop(owner_id, None)

    if data.startswith("ctry_cancel:"):
        await callback_query.answer("Cancelled.")
    elif data.startswith("ctry_toggle_enabled:"):
        doc["enabled"] = not doc.get("enabled", True)
        await save_country_filter(owner_id, doc)
        await callback_query.answer(f"Filter turned {'on' if doc['enabled'] else 'off'}.")

    elif data.startswith("ctry_toggle_mode:"):
        doc["mode"] = "include" if doc.get("mode", "exclude") == "exclude" else "exclude"
        await save_country_filter(owner_id, doc)
        await callback_query.answer(f"Mode set to {doc['mode']}.")

    elif data.startswith("ctry_clear:"):
        doc["codes"] = []
        await save_country_filter(owner_id, doc)
        await callback_query.answer("Country list cleared.")

    try:
        await callback_query.message.edit_text(
            _format_status(doc),
            reply_markup=_build_keyboard(owner_id, doc),
        )
    except Exception as e:
        if "message is not modified" not in str(e):
            logger.warning("countries edit error: %s", e)

    return True
