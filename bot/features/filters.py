
import json
import logging
from datetime import datetime

from aiogram import types
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from bot import ui
from bot.core.db import get_current_account, get_user_filters, set_user_filters
from bot.core import meeff
from bot.core.net import shared_session

logger = logging.getLogger(__name__)


NATIONALITY_COUNTRIES = [
    ("RU", "🇷🇺"), ("UA", "🇺🇦"), ("BY", "🇧🇾"), ("PL", "🇵🇱"),
    ("CZ", "🇨🇿"), ("SK", "🇸🇰"), ("HU", "🇭🇺"), ("RO", "🇷🇴"),
    ("BG", "🇧🇬"), ("RS", "🇷🇸"), ("HR", "🇭🇷"), ("MD", "🇲🇩"),
    ("LT", "🇱🇹"), ("LV", "🇱🇻"), ("EE", "🇪🇪"), ("FI", "🇫🇮"),
    ("SE", "🇸🇪"), ("NO", "🇳🇴"), ("DK", "🇩🇰"), ("NL", "🇳🇱"),
    ("DE", "🇩🇪"), ("AT", "🇦🇹"), ("CH", "🇨🇭"), ("BE", "🇧🇪"),
    ("FR", "🇫🇷"), ("GB", "🇬🇧"), ("IE", "🇮🇪"), ("IT", "🇮🇹"),
    ("ES", "🇪🇸"), ("PT", "🇵🇹"), ("GR", "🇬🇷"), ("TR", "🇹🇷"),
    ("US", "🇺🇸"), ("CA", "🇨🇦"), ("AU", "🇦🇺"), ("NZ", "🇳🇿"),
    ("BR", "🇧🇷"), ("ZA", "🇿🇦"), ("IR", "🇮🇷"), ("PH", "🇵🇭"),
    ("PK", "🇵🇰"), ("IN", "🇮🇳"), ("CN", "🇨🇳"), ("JP", "🇯🇵"),
    ("KR", "🇰🇷"),
]

NATIONALITY_COLUMNS = 4

GENDER_MAP = {"male": 6, "female": 5, "all": 7}


def get_filter_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="Gender", callback_data="filter_gender"),
            InlineKeyboardButton(text="Age", callback_data="filter_age"),
        ],
        [InlineKeyboardButton(text="Nationality", callback_data="filter_nationality")],
        [InlineKeyboardButton(text=ui.BTN_BACK, callback_data="back_to_menu")],
    ])


def get_gender_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="All Gender", callback_data="filter_gender_all")],
        [InlineKeyboardButton(text="Male", callback_data="filter_gender_male")],
        [InlineKeyboardButton(text="Female", callback_data="filter_gender_female")],
        [InlineKeyboardButton(text=ui.BTN_BACK, callback_data="filter_back")],
    ])


def get_age_keyboard() -> InlineKeyboardMarkup:
    ages = list(range(18, 50))
    max_per_row = 8
    rows = [
        [InlineKeyboardButton(text=str(a), callback_data=f"filter_age_{a}")
         for a in ages[i:i + max_per_row]]
        for i in range(0, len(ages), max_per_row)
    ]
    rows.append([InlineKeyboardButton(text=ui.BTN_BACK, callback_data="filter_back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_nationality_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text=f"{flag} {code}", callback_data=f"filter_nationality_{code}")
        for code, flag in NATIONALITY_COUNTRIES
    ]
    grid = [buttons[i:i + NATIONALITY_COLUMNS] for i in range(0, len(buttons), NATIONALITY_COLUMNS)]
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="All Countries", callback_data="filter_nationality_all")],
        *grid,
        [InlineKeyboardButton(text=ui.BTN_BACK, callback_data="filter_back")],
    ])


def _build_filter_data(existing: dict) -> dict:
    return {
        "filterGenderType": existing.get("filterGenderType", 5),
        "filterBirthYearFrom": existing.get("filterBirthYearFrom", 1995),
        "filterBirthYearTo": datetime.now().year - 18,
        "filterDistance": 510,
        "filterLanguageCodes": existing.get("filterLanguageCodes", ""),
        "filterNationalityBlock": existing.get("filterNationalityBlock", 0),
        "filterNationalityCode": existing.get("filterNationalityCode", ""),
        "filterMinProfileImageCount": existing.get("filterMinProfileImageCount", 2),
        "filterFaceVerifiedOnly": existing.get("filterFaceVerifiedOnly", False),
        "filterRecentlyActiveOnly": existing.get("filterRecentlyActiveOnly", False),
        "locale": "en",
    }


async def filter_command(msg, edit: bool = False) -> None:
    user_id = getattr(msg, "chat", msg).id
    token = await get_current_account(user_id)
    text = (
        ui.panel("Filters", "set your preferences")
        if token
        else ui.warning("No active account", "Select one in Tools → Accounts.")
    )
    if edit and hasattr(msg, "edit_text"):
        await msg.edit_text(text, reply_markup=get_filter_keyboard())
    else:
        await msg.answer(text, reply_markup=get_filter_keyboard())


async def set_filter(callback_query: types.CallbackQuery) -> None:
    user_id = callback_query.from_user.id
    token = await get_current_account(user_id)
    if not token:
        await callback_query.message.edit_text(
            ui.warning("No active account", "Select one in Tools → Accounts."),
            reply_markup=get_filter_keyboard(),
        )
        await callback_query.answer()
        return

    d = callback_query.data
    existing = (await get_user_filters(user_id, token)) or {}
    filter_data = _build_filter_data(existing)


    if d == "filter_gender":
        await callback_query.message.edit_text(
            ui.panel("Gender", "select a filter"), reply_markup=get_gender_keyboard()
        )
        await callback_query.answer()
        return

    if d == "filter_age":
        await callback_query.message.edit_text(
            ui.panel("Age", "select a minimum age"), reply_markup=get_age_keyboard()
        )
        await callback_query.answer()
        return

    if d == "filter_nationality":
        await callback_query.message.edit_text(
            ui.panel("Nationality", "select a country"), reply_markup=get_nationality_keyboard()
        )
        await callback_query.answer()
        return

    if d == "filter_back":
        await filter_command(callback_query.message, edit=True)
        await callback_query.answer()
        return


    if d.startswith("filter_gender_"):
        gender = d.split("_")[-1]
        filter_data["filterGenderType"] = GENDER_MAP.get(gender, 5)
        confirm_msg = ui.success("Filter updated", ui.kv("Gender", gender.capitalize()))

    elif d.startswith("filter_age_"):
        age = int(d.split("_")[-1])
        filter_data["filterBirthYearFrom"] = datetime.now().year - age
        confirm_msg = ui.success("Filter updated", ui.kv("Minimum age", age))

    elif d.startswith("filter_nationality_"):
        nationality = d.split("_")[-1]
        filter_data["filterNationalityCode"] = "" if nationality == "all" else nationality
        confirm_msg = ui.success("Filter updated", ui.kv("Nationality", "All" if nationality == "all" else nationality.upper()))

    else:
        return

    await set_user_filters(user_id, token, filter_data)

    headers = meeff.headers(token)
    async with shared_session() as session:
        async with session.post(meeff.FILTER_URL, data=json.dumps(filter_data), headers=headers) as resp:
            if resp.status == 200:
                await callback_query.message.edit_text(
                    f"{confirm_msg}\n\n{ui.panel('Filters', 'set your preferences')}",
                    reply_markup=get_filter_keyboard(),
                )
            else:
                resp_text = await resp.text()
                logger.warning("Filter update failed (%s): %s", resp.status, resp_text)
                await callback_query.message.edit_text(
                    ui.failure("Filter update failed", f"<code>{ui.esc(resp_text[:300])}</code>"),
                    reply_markup=get_filter_keyboard(),
                )

    await callback_query.answer()
