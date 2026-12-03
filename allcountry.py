import asyncio
import html
import logging
from datetime import datetime

import aiohttp
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from blocklist import is_blocklist_active, add_to_temporary_blocklist, get_user_blocklist
from common import ANSWER_URL, FILTER_URL, NO_EXPLORE_URL_TEXT, meeff_headers
from db import get_explore_url
from requests import format_elapsed, format_user, pin_status, safe_edit, unpin_status

logger = logging.getLogger(__name__)

COUNTRIES = [
    "AF", "AX", "AL", "DZ", "AS", "AD", "AO", "AI", "AQ", "AG", "AR", "AM", "AW", "AU", "AT", "AZ",
    "BS", "BH", "BD", "BB", "BY", "BE", "BZ", "BJ", "BM", "BT", "BO", "BQ", "BA", "BW", "BV", "BR",
    "IO", "BN", "BG", "BF", "BI", "CV", "KH", "CM", "CA", "KY", "CF", "TD", "CL", "CN", "CX", "CC",
    "CO", "KM", "CG", "CD", "CK", "CR", "CI", "HR", "CU", "CW", "CY", "CZ", "DK", "DJ", "DM", "DO",
    "EC", "EG", "SV", "GQ", "ER", "EE", "SZ", "ET", "FK", "FO", "FJ", "FI", "FR", "GF", "PF", "TF",
    "GA", "GM", "GE", "DE", "GH", "GI", "GR", "GL", "GD", "GP", "GU", "GT", "GG", "GN", "GW", "GY",
    "HT", "HM", "VA", "HN", "HK", "HU", "IS", "IN", "ID", "IR", "IQ", "IE", "IM", "IL", "IT", "JM",
    "JP", "JE", "JO", "KZ", "KE", "KI", "KP", "KR", "KW", "KG", "LA", "LV", "LB", "LS", "LR", "LY",
    "LI", "LT", "LU", "MO", "MG", "MW", "MY", "MV", "ML", "MT", "MH", "MQ", "MR", "MU", "YT", "MX",
    "FM", "MD", "MC", "MN", "ME", "MS", "MA", "MZ", "MM", "NA", "NR", "NP", "NL", "NC", "NZ", "NI",
    "NE", "NG", "NU", "NF", "MK", "MP", "NO", "OM", "PK", "PW", "PS", "PA", "PG", "PY", "PE", "PH",
    "PN", "PL", "PT", "PR", "QA", "RE", "RO", "RU", "RW", "BL", "SH", "KN", "LC", "MF", "PM", "VC",
    "WS", "SM", "ST", "SA", "SN", "RS", "SC", "SL", "SG", "SX", "SK", "SI", "SB", "SO", "ZA", "GS",
    "SS", "ES", "LK", "SD", "SR", "SJ", "SE", "CH", "SY", "TW", "TJ", "TZ", "TH", "TL", "TG", "TK",
    "TO", "TT", "TN", "TR", "TM", "TC", "TV", "UG", "UA", "AE", "GB", "US", "UM", "UY", "UZ", "VU",
    "VE", "VN", "VG", "VI", "WF", "EH", "YE", "ZM", "ZW"
]
REQUESTS_PER_COUNTRY = 2
FILTER_BIRTH_YEAR_FROM = 1981
MIN_AGE = 18

ALL_COUNTRIES_CHOICE_MARKUP = InlineKeyboardMarkup(inline_keyboard=[
    [
        InlineKeyboardButton(text="Current", callback_data="allcountries_current"),
        InlineKeyboardButton(text="All", callback_data="allcountries_all"),
    ],
    [InlineKeyboardButton(text="Cancel", callback_data="allcountries_cancel")],
])
ALL_COUNTRIES_ALL_CONFIRM_MARKUP = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="Confirm", callback_data="allcountries_confirm")],
    [InlineKeyboardButton(text="Cancel", callback_data="allcountries_cancel")],
])
ALL_COUNTRIES_STOP_MARKUP = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="Stop Requests", callback_data="allcountries_stop")],
])


def format_progress_single(account_name, country_code, added, countries_processed):
    return (
        "<b>[ ALL COUNTRIES ]</b>\n"
        f"Account: {html.escape(account_name)}\n"
        f"Country: {country_code}\n"
        f"├ Sent: {added}\n"
        f"├ Countries processed: {countries_processed}\n"
        "\nProcessing... (Press Stop to interrupt)"
    )


def format_result_single(account_name, total_added, countries_processed, start_time, end_time,
                         like_exceeded=False, finished_by_user=False):
    status = "<b>[ STOPPED ]</b>" if finished_by_user else "<b>[ DONE ]</b>"
    extra = "\n<b>Like limit exceeded!</b>" if like_exceeded else ""
    return (
        f"{status}\n"
        f"Account: {html.escape(account_name)}{extra}\n"
        f"\n• Total Requests Sent: {total_added}"
        f"\n• Countries Processed: {countries_processed}"
        f"\nTime used: {format_elapsed(start_time, end_time)}"
    )


async def update_country_filter(session, headers, country_code):
    data = {
        "filterGenderType": 5,
        "filterBirthYearFrom": FILTER_BIRTH_YEAR_FROM,
        "filterBirthYearTo": datetime.now().year - MIN_AGE,
        "filterDistance": 510,
        "filterLanguageCodes": "",
        "filterNationalityBlock": 0,
        "filterNationalityCode": country_code,
        "filterMinProfileImageCount": 2,
        "filterFaceVerifiedOnly": False,
        "filterRecentlyActiveOnly": False,
        "locale": "en",
    }
    try:
        async with session.post(FILTER_URL, json=data, headers=headers) as resp:
            if resp.status != 200:
                logger.error("Failed to update country: %s, status: %s", country_code, resp.status)
    except Exception as e:
        logger.error("Error updating country filter for %s: %s", country_code, e)


async def fetch_users(session, headers, user_id):
    url = await get_explore_url(user_id)
    if not url:
        return None
    try:
        async with session.get(url, headers=headers) as resp:
            if resp.status == 200:
                return (await resp.json(content_type=None)).get("users", [])
    except Exception as e:
        logger.error("Error fetching users: %s", e)
    return []


async def like_user(session, headers, user_id):
    try:
        async with session.get(ANSWER_URL.format(user_id=user_id), headers=headers) as resp:
            if resp.status == 429:
                return False
            data = await resp.json(content_type=None)
            if isinstance(data, dict) and data.get("errorCode") == "LikeExceeded":
                return False
    except Exception as e:
        logger.error("Error liking user %s: %s", user_id, e)
    return True


async def run_all_countries_token(user_id, state, bot, token, account_name):
    start_time = datetime.now()
    if not token:
        await safe_edit(
            bot, user_id, state["status_message_id"],
            "No active account found. Please set an account before starting All Countries feature.",
        )
        state["running"] = False
        state["finalized"] = True
        return 0, 0, False

    headers = meeff_headers(token)
    requests_sent = countries_processed = 0
    like_limit_exceeded = False

    async with aiohttp.ClientSession() as session:
        for country_code in COUNTRIES:
            if not state.get("running"):
                break
            await update_country_filter(session, headers, country_code)
            users = await fetch_users(session, headers, user_id)
            if users is None:
                await safe_edit(bot, user_id, state["status_message_id"], NO_EXPLORE_URL_TEXT)
                state["running"] = False
                return 0, 0, False
            country_requests = 0
            countries_processed += 1
            for user in users:
                if country_requests >= REQUESTS_PER_COUNTRY or not state.get("running"):
                    break
                blocklist_active = await is_blocklist_active(user_id)
                if blocklist_active and user["_id"] in await get_user_blocklist(user_id):
                    continue

                if not await like_user(session, headers, user["_id"]):
                    like_limit_exceeded = True
                    break

                if blocklist_active:
                    await add_to_temporary_blocklist(user_id, user["_id"])

                requests_sent += 1
                country_requests += 1
                await safe_edit(
                    bot, user_id, state["status_message_id"],
                    format_progress_single(account_name, country_code, requests_sent, countries_processed),
                    ALL_COUNTRIES_STOP_MARKUP,
                )
                try:
                    await bot.send_message(user_id, format_user(user), parse_mode="HTML")
                except Exception as e:
                    logger.debug("send_message failed: %s", e)
                await asyncio.sleep(1)
            if like_limit_exceeded:
                break
            await asyncio.sleep(1)
    end_time = datetime.now()
    state["finalized"] = True
    await safe_edit(
        bot, user_id, state["status_message_id"],
        format_result_single(
            account_name, requests_sent, countries_processed,
            start_time, end_time,
            like_exceeded=like_limit_exceeded,
            finished_by_user=not state.get("running", True),
        ),
    )
    return requests_sent, countries_processed, like_limit_exceeded


async def _start_status(callback_query, bot, user_id, state, text) -> None:
    await callback_query.message.edit_text(text, reply_markup=ALL_COUNTRIES_STOP_MARKUP, parse_mode="HTML")
    state["status_message_id"] = callback_query.message.message_id
    await pin_status(bot, user_id, state, callback_query.message.message_id)


async def handle_all_countries_callback(
    callback_query, state, bot, user_id,
    get_current_account, get_tokens, start_markup,
):
    data = callback_query.data

    if data == "all_countries":
        await callback_query.message.edit_text(
            "How would you like to run All Countries feature?",
            reply_markup=ALL_COUNTRIES_CHOICE_MARKUP,
        )
        await callback_query.answer()
        return True

    if data == "allcountries_all":
        tokens = await get_tokens(user_id)
        if not tokens:
            await callback_query.message.edit_text("No accounts found.", reply_markup=start_markup)
            await callback_query.answer()
            return True
        account_lines = "\n".join(
            f"{idx + 1}. {html.escape(t.get('name', f'Account {idx + 1}'))}" for idx, t in enumerate(tokens)
        )
        await callback_query.message.edit_text(
            f"You chose to run All Countries for ALL accounts. Press Confirm to proceed.\n\n"
            f"Accounts to process:\n{account_lines}",
            reply_markup=ALL_COUNTRIES_ALL_CONFIRM_MARKUP,
            parse_mode="HTML",
        )
        state["pending_allcountries_all"] = True
        await callback_query.answer()
        return True

    if data == "allcountries_confirm":
        if not state.get("pending_allcountries_all"):
            await callback_query.answer("Nothing to confirm.")
            return True
        state.pop("pending_allcountries_all", None)
        await callback_query.answer("Starting…")
        tokens = await get_tokens(user_id)
        if not tokens:
            await callback_query.message.edit_text("No accounts found.", reply_markup=start_markup)
            return True
        per_account_requests_sent = []
        total_countries = total_requests = 0
        like_limit_exceeded = False
        for idx, token_info in enumerate(tokens):
            account_name = token_info.get("name", f"Account {idx + 1}")
            state["running"] = True
            state["finalized"] = False
            await _start_status(
                callback_query, bot, user_id, state,
                f"Account {idx + 1}: {html.escape(account_name)}\nStarting All Countries feature...",
            )
            requests_sent, countries_processed, like_limit = await run_all_countries_token(
                user_id, state, bot, token_info["token"], account_name
            )
            per_account_requests_sent.append(requests_sent)
            total_countries = max(total_countries, countries_processed)
            total_requests += requests_sent
            like_limit_exceeded = like_limit_exceeded or like_limit
            await unpin_status(bot, user_id, state)
            if not state.get("running"):
                break
        state["running"] = False
        state["finalized"] = True
        summary_text = (
            f"Total Accounts: {len(per_account_requests_sent)}\n"
            f"Countries: {total_countries}\n"
            f"Requests sent successfully ({total_requests})\n"
            f"({' | '.join(str(x) for x in per_account_requests_sent)})"
        )
        if like_limit_exceeded:
            summary_text += "\nLike limit exceeded."
        await callback_query.message.edit_text(summary_text, reply_markup=start_markup)
        return True

    if data == "allcountries_cancel":
        state.pop("pending_allcountries_all", None)
        await callback_query.message.edit_text("All Countries operation cancelled.", reply_markup=start_markup)
        await callback_query.answer("Cancelled.")
        return True

    if data == "allcountries_current":
        if state.get("running"):
            await callback_query.answer("Another process is already running!")
            return True
        await callback_query.answer("Starting…")
        tokens = await get_tokens(user_id)
        current_token = await get_current_account(user_id)
        account_name = next((t.get("name", "Current") for t in tokens if t["token"] == current_token), "Current")
        state.update({"running": True, "finalized": False})
        await _start_status(
            callback_query, bot, user_id, state,
            f"Account: {html.escape(account_name)}\nStarting All Countries feature...",
        )
        await run_all_countries_token(user_id, state, bot, current_token, account_name)
        await unpin_status(bot, user_id, state)
        state["running"] = False
        state["finalized"] = True
        return True

    if data == "allcountries_stop":
        if not state.get("running"):
            await callback_query.answer("All Countries is not running!")
            return True
        if state.get("finalized"):
            await callback_query.answer("Stopped.")
            return True
        state["finalized"] = True
        state["running"] = False
        await unpin_status(bot, user_id, state)
        await callback_query.answer("Stopped.")
        return True

    return False
