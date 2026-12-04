"""
allcountry.py — Cycle through every country and send friend requests.

For each country the filter is updated to that country, then up to
REQUESTS_PER_COUNTRY users are liked before moving on.
"""

import asyncio
import html
import logging
import time
from datetime import datetime

import aiohttp
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from blocklist import add_to_temporary_blocklist, is_blocklist_active, is_user_blocked
from db import get_explore_url
from requests import CardBuffer, UPDATE_INTERVAL, format_user, safe_edit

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
    "VE", "VN", "VG", "VI", "WF", "EH", "YE", "ZM", "ZW",
]

REQUESTS_PER_COUNTRY = 2

_BASE_HEADERS = {
    "User-Agent": "okhttp/4.12.0",
    "Accept-Encoding": "gzip",
    "Content-Type": "application/json; charset=utf-8",
}

ALL_COUNTRIES_CHOICE_MARKUP = InlineKeyboardMarkup(inline_keyboard=[
    [
        InlineKeyboardButton(text="Current", callback_data="allcountries_current"),
        InlineKeyboardButton(text="All",     callback_data="allcountries_all"),
    ],
    [InlineKeyboardButton(text="Cancel", callback_data="allcountries_cancel")],
])
ALL_COUNTRIES_ALL_CONFIRM_MARKUP = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="Confirm", callback_data="allcountries_confirm")],
    [InlineKeyboardButton(text="Cancel",  callback_data="allcountries_cancel")],
])
ALL_COUNTRIES_STOP_MARKUP = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="Stop Requests", callback_data="stop")],
])


def _format_time_used(start: datetime, end: datetime) -> str:
    total = int((end - start).total_seconds())
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m}m {s}s"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def _format_progress(account_name: str, country_code: str,
                     added: int, countries_processed: int) -> str:
    return (
        f"<b>[ ALL COUNTRIES ]</b>\n"
        f"Account: {html.escape(account_name)}\n"
        f"Country: {country_code}\n"
        f"├ Sent: {added}\n"
        f"├ Countries processed: {countries_processed}\n"
        "\nProcessing... (Press Stop to interrupt)"
    )


def _format_result(account_name: str, total_added: int, countries_processed: int,
                   start: datetime, end: datetime,
                   like_exceeded: bool = False, stopped_by_user: bool = False) -> str:
    status = "<b>[ STOPPED ]</b>" if stopped_by_user else "<b>[ DONE ]</b>"
    extra = "\n<b>Like limit exceeded!</b>" if like_exceeded else ""
    return (
        f"{status}\n"
        f"Account: {html.escape(account_name)}{extra}\n\n"
        f"• Total Requests Sent: {total_added}\n"
        f"• Countries Processed: {countries_processed}\n"
        f"Time used: {_format_time_used(start, end)}"
    )


async def _update_country_filter(session: aiohttp.ClientSession,
                                 headers: dict, country_code: str) -> None:
    url = "https://api.meeff.com/user/updateFilter/v1"
    data = {
        "filterGenderType": 5,
        "filterBirthYearFrom": 1981,
        "filterBirthYearTo": 2007,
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
        async with session.post(url, json=data, headers=headers) as resp:
            if resp.status != 200:
                logger.error("Failed to update country filter to %s: %s", country_code, resp.status)
    except Exception as e:
        logger.error("Error updating country filter for %s: %s", country_code, e)


async def _fetch_users(session: aiohttp.ClientSession, headers: dict,
                       user_id) -> list | None:
    """Return list of users, or None if no explore URL is configured."""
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


async def _like_user(session: aiohttp.ClientSession, headers: dict, target_id: str) -> bool:
    """Like a user. Returns False if the rate limit was hit (HTTP 429)."""
    url = f"https://api.meeff.com/user/undoableAnswer/v5/?userId={target_id}&isOkay=1"
    try:
        async with session.get(url, headers=headers) as resp:
            return resp.status != 429
    except Exception as e:
        logger.error("Error liking user %s: %s", target_id, e)
        return True  # don't abort the loop on network errors


async def run_all_countries_token(user_id, state: dict, bot,
                                   token: str, account_name: str):
    """Run the all-countries loop for a single token.

    Returns (requests_sent, countries_processed, like_limit_exceeded).
    """
    start_time = datetime.now()
    if not token:
        await bot.edit_message_text(
            chat_id=user_id, message_id=state["status_message_id"],
            text="No active account found. Please set an account before starting All Countries.",
        )
        return 0, 0, False

    headers = {**_BASE_HEADERS, "meeff-access-token": token}
    requests_sent = 0
    countries_processed = 0
    like_limit_exceeded = False
    cards = CardBuffer(bot, user_id)
    last_edit = 0.0

    async with aiohttp.ClientSession() as session:
        for country_code in COUNTRIES:
            if not state.get("running"):
                break

            await _update_country_filter(session, headers, country_code)
            users = await _fetch_users(session, headers, user_id)

            if users is None:
                # No explore URL configured
                await safe_edit(
                    bot, user_id, state["status_message_id"],
                    "⚠️ <b>No Explore URL saved.</b>\n\n"
                    "Please send your Explore URL in chat to continue.\n"
                    "It should start with: <code>https://api.meeff.com/user/explore/</code>",
                )
                state["running"] = False
                await cards.flush(force=True)
                return 0, 0, False

            countries_processed += 1
            country_requests = 0

            for user in users:
                if country_requests >= REQUESTS_PER_COUNTRY or not state.get("running"):
                    break

                # Blocklist (only when enabled): skip blocked users; record the user as
                # temporary only after the like actually went through.
                blocklist_on = await is_blocklist_active(user_id)
                if blocklist_on and await is_user_blocked(user_id, user["_id"]):
                    continue

                if not await _like_user(session, headers, user["_id"]):
                    like_limit_exceeded = True
                    break

                if blocklist_on:
                    await add_to_temporary_blocklist(user_id, user["_id"])

                requests_sent += 1
                country_requests += 1
                state["total_added_friends"] = requests_sent
                now = time.monotonic()
                if now - last_edit > UPDATE_INTERVAL:
                    last_edit = now
                    await safe_edit(
                        bot, user_id, state["status_message_id"],
                        _format_progress(account_name, country_code, requests_sent, countries_processed),
                        ALL_COUNTRIES_STOP_MARKUP,
                    )
                cards.add(format_user(user))
                await cards.flush()
                await asyncio.sleep(1)

            state["countries_processed"] = countries_processed
            state["total_added_friends"] = requests_sent

            if like_limit_exceeded:
                break
            await asyncio.sleep(1)

    await cards.flush(force=True)
    end_time = datetime.now()
    state["finalized"] = True
    await safe_edit(
        bot, user_id, state["status_message_id"],
        _format_result(
            account_name, requests_sent, countries_processed, start_time, end_time,
            like_exceeded=like_limit_exceeded,
            stopped_by_user=not state.get("running", True),
        ),
    )
    return requests_sent, countries_processed, like_limit_exceeded


async def run_all_countries(user_id, state: dict, bot, get_current_account,
                             account_name: str | None = None):
    token = await get_current_account(user_id)
    return await run_all_countries_token(user_id, state, bot, token, account_name or "Current")


async def handle_all_countries_callback(
    callback_query, state, bot, user_id,
    get_current_account, get_tokens, set_current_account,
    run_all_countries, start_markup,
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
            f"{i+1}. {t.get('name', f'Account {i+1}')}" for i, t in enumerate(tokens)
        )
        await callback_query.message.edit_text(
            f"You chose to run All Countries for ALL accounts. Press Confirm to proceed.\n\n"
            f"Accounts to process:\n{account_lines}",
            reply_markup=ALL_COUNTRIES_ALL_CONFIRM_MARKUP,
        )
        state["pending_allcountries_all"] = True
        await callback_query.answer()
        return True

    if data == "allcountries_confirm":
        if not state.get("pending_allcountries_all"):
            await callback_query.answer("Nothing to confirm.")
            return True
        tokens = await get_tokens(user_id)
        if not tokens:
            await callback_query.message.edit_text("No accounts found.", reply_markup=start_markup)
            await callback_query.answer()
            state.pop("pending_allcountries_all", None)
            return True
        per_account_sent = []
        total_countries = 0
        total_requests = 0
        like_limit_exceeded = False
        for idx, token_info in enumerate(tokens):
            account_name = token_info.get("name", f"Account {idx + 1}")
            token = token_info["token"]
            state.update({"running": True, "finalized": False})
            await callback_query.message.edit_text(
                f"Account {idx+1}: {html.escape(account_name)}\nStarting All Countries feature...",
                reply_markup=ALL_COUNTRIES_STOP_MARKUP, parse_mode="HTML",
            )
            state["status_message_id"] = callback_query.message.message_id
            state["pinned_message_id"] = callback_query.message.message_id
            try:
                await bot.pin_chat_message(chat_id=user_id, message_id=state["pinned_message_id"])
            except Exception:
                pass
            sent, countries, like_limit = await run_all_countries_token(
                user_id, state, bot, token, account_name
            )
            per_account_sent.append(sent)
            total_countries = max(total_countries, countries)
            total_requests += sent
            if like_limit:
                like_limit_exceeded = True
            try:
                await bot.unpin_chat_message(chat_id=user_id, message_id=state["pinned_message_id"])
            except Exception:
                pass
            state["pinned_message_id"] = None
            if not state.get("running"):
                break

        summary = (
            f"Total Accounts: {len(per_account_sent)}\n"
            f"Countries: {total_countries}\n"
            f"Requests sent successfully ({total_requests})\n"
            f"({' | '.join(str(x) for x in per_account_sent)})"
        )
        if like_limit_exceeded:
            summary += "\nLike limit exceeded."
        await callback_query.message.edit_text(summary, reply_markup=start_markup)
        await callback_query.answer()
        state.pop("pending_allcountries_all", None)
        return True

    if data == "allcountries_cancel":
        state.pop("pending_allcountries_all", None)
        await callback_query.message.edit_text(
            "All Countries operation cancelled.", reply_markup=start_markup
        )
        await callback_query.answer("Cancelled.")
        return True

    if data == "allcountries_current":
        if state.get("running"):
            await callback_query.answer("Another process is already running!")
            return True
        tokens = await get_tokens(user_id)
        current_token = await get_current_account(user_id)
        account_name = next(
            (t.get("name", "Current") for t in tokens if t["token"] == current_token), "Current"
        )
        state.update({"running": True, "finalized": False})
        await callback_query.message.edit_text(
            f"Account: {html.escape(account_name)}\nStarting All Countries feature...",
            reply_markup=ALL_COUNTRIES_STOP_MARKUP, parse_mode="HTML",
        )
        state["status_message_id"] = callback_query.message.message_id
        state["pinned_message_id"] = callback_query.message.message_id
        try:
            await bot.pin_chat_message(chat_id=user_id, message_id=state["pinned_message_id"])
        except Exception:
            pass
        await run_all_countries_token(user_id, state, bot, current_token, account_name)
        pin_id = state.get("pinned_message_id")
        if pin_id:
            try:
                await bot.unpin_chat_message(chat_id=user_id, message_id=pin_id)
            except Exception:
                pass
            state["pinned_message_id"] = None
        state["running"] = False
        state["finalized"] = True
        return True

    if data == "stop":
        if not state.get("running"):
            await callback_query.answer("All Countries is not running!")
            return True
        if state.get("finalized"):
            await callback_query.answer("Stopped.")
            return True
        state["finalized"] = True
        state["running"] = False
        pin_id = state.get("pinned_message_id")
        if pin_id:
            try:
                await bot.unpin_chat_message(chat_id=user_id, message_id=pin_id)
            except Exception:
                pass
            state["pinned_message_id"] = None
        await callback_query.answer("Stopped.")
        return True

    return False
