
import asyncio
import itertools
import logging
import random
from datetime import datetime

import aiohttp
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

from bot.core import meeff
from bot import ui
from bot.core.db import set_token, set_info_card, set_user_filters, set_device_info
from bot.core.devices import random_device_info
from bot.features.signup import DEFAULT_FILTER, try_signup, signin_with_retry, login_failure_reason, resend_verification_email, meeff_upload_image
from bot.core import net
from bot.core.net import shared_session

logger = logging.getLogger(__name__)

ACCOUNT_GAP_SECONDS = 3

SPAMMER_MENU = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text=ui.BTN_CANCEL, callback_data="mass_menu")]
])
SPAMMER_DONE_PHOTOS = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text=ui.BTN_DONE, callback_data="mass_photos_done")],
    [InlineKeyboardButton(text=ui.BTN_CANCEL, callback_data="mass_menu")]
])
SPAMMER_FINAL_DONE = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text=ui.BTN_CLOSE, callback_data="mass_close")]
])

def get_verify_markup():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Verify All", callback_data="mass_verify_all")],
        [InlineKeyboardButton(text="Resend All", callback_data="mass_resend_all")],
        [InlineKeyboardButton(text=ui.BTN_DONE, callback_data="mass_final_done")],
        [InlineKeyboardButton(text=ui.BTN_CLOSE, callback_data="mass_menu")]
    ])

mass_states = {}

PHOTO_LIMIT = 6
SPAMMER_COUNTRY_PROMPT = "Enter a 2–3 letter country code, for example <code>US</code>, or <code>all</code> for every country."


def ask(step: str, text: str) -> str:
    return ui.prompt("Mass sign-up", step, text)

def generate_gmail_dot_variants(email):
    if '@' not in email:
        return []
    local, domain = email.lower().split('@', 1)
    if domain != "gmail.com":
        return [email]
    positions = list(range(1, len(local)))
    combos = []
    for i in range(0, len(positions) + 1):
        for dots in itertools.combinations(positions, i):
            s = list(local)
            for offset, pos in enumerate(dots):
                s.insert(pos + offset, '.')
            combos.append("".join(s) + '@gmail.com')
    combos = list(set(combos))
    return combos


async def _check_email_available(session: aiohttp.ClientSession, email: str) -> bool:
    url = meeff.CHECK_EMAIL_URL
    payload = {"email": email, "locale": "en"}
    headers = meeff.headers()
    try:
        async with session.post(url, json=payload, headers=headers) as resp:
            try:
                resp_json = await resp.json(content_type=None)
            except Exception:
                resp_json = {}
            if resp.status == 406 or resp_json.get("errorCode") == "AlreadyInUse":
                return False
            return True
    except Exception:
        return False

async def check_many_emails(emails, needed, concurrency=20):
    random.shuffle(emails)
    sem = asyncio.Semaphore(concurrency)
    found = []
    found_lock = asyncio.Lock()
    stop_event = asyncio.Event()

    async with net.new_session(limit=concurrency) as session:
        async def worker(email):
            if stop_event.is_set():
                return
            async with sem:
                if stop_event.is_set():
                    return
                ok = await _check_email_available(session, email)
                if ok:
                    async with found_lock:
                        if len(found) < needed:
                            found.append(email)
                        if len(found) >= needed:
                            stop_event.set()

        tasks = [asyncio.ensure_future(worker(e)) for e in emails]

        while not stop_event.is_set() and any(not t.done() for t in tasks):
            await asyncio.sleep(0.05)

        for t in tasks:
            if not t.done():
                t.cancel()

        await asyncio.gather(*tasks, return_exceptions=True)

    return found

async def mass_command(message: Message):
    mass_states[message.chat.id] = {"stage": "menu"}
    await message.answer(ask("Accounts", "How many accounts should be created? Enter a number from 2 to 50."), reply_markup=SPAMMER_MENU)

async def mass_message_handler(message: Message):
    user_id = message.chat.id
    state = mass_states.get(user_id)
    if not state:
        return False
    if message.text and message.text.startswith("/"):
        if state.get("stage") == "ask_photos" and message.text.strip().lower() == "/done":
            state["stage"] = "ask_country"
            await message.answer(ask("Filter country", SPAMMER_COUNTRY_PROMPT), reply_markup=SPAMMER_MENU)
            return True
        return False

    if state.get("stage") == "menu":
        try:
            count = int(message.text.strip())
            if not (2 <= count <= 50):
                await message.answer(ui.warning("Invalid number", "Enter a number from 2 to 50."), reply_markup=SPAMMER_MENU)
                return True
            state["count"] = count
            state["stage"] = "ask_email"
            await message.answer(ask("Gmail address", "Enter the base Gmail address, for example <code>john.doe@gmail.com</code>.\nOnly Gmail addresses are supported."), reply_markup=SPAMMER_MENU)
        except Exception:
            await message.answer(ui.warning("Invalid number", "Enter a number from 2 to 50."), reply_markup=SPAMMER_MENU)
        return True

    if state.get("stage") == "ask_email":
        email = message.text.strip().lower()
        if not (email.endswith('@gmail.com') and '@' in email):
            await message.answer(ui.warning("Gmail required", "Only <code>@gmail.com</code> addresses are supported."), reply_markup=SPAMMER_MENU)
            return True
        state["email"] = email
        dot_variants = generate_gmail_dot_variants(email)
        state["dot_variants"] = dot_variants
        state["stage"] = "finding_emails"
        checking_msg = await message.answer(ui.working("Checking available addresses") + "\n\n" + ui.kv("Variants found", len(dot_variants)) + "\n" + ui.hint("This may take a while."))
        available_emails = await check_many_emails(dot_variants, needed=state["count"])
        wanted = state["count"]
        if len(available_emails) < wanted:
            await checking_msg.edit_text(
                ui.warning(
                    "Not enough addresses",
                    f"{ui.kv('Variants found', len(dot_variants))}\n"
                    f"{ui.kv('Available', f'{len(available_emails)} of {wanted}')}\n"
                    + "\n".join(f"<code>{ui.esc(e)}</code>" for e in available_emails)
                    + "\n\nTry a different base address or a lower count.",
                ),
                reply_markup=SPAMMER_MENU,
            )
            state["stage"] = "ask_email"
            return True
        state["emails"] = available_emails[:state["count"]]
        await checking_msg.edit_text(
            ui.success(
                f"{len(state['emails'])} addresses available",
                "\n".join(f"<code>{ui.esc(e)}</code>" for e in state["emails"]),
            )
            + "\n\n"
            + ask("Password", "Enter the password to use for all accounts."),
            reply_markup=SPAMMER_MENU,
        )
        state["stage"] = "ask_password"
        return True

    if state.get("stage") == "ask_password":
        state["password"] = message.text.strip()
        state["stage"] = "ask_name"
        await message.answer(ask("Name", "Enter the display name for all accounts."), reply_markup=SPAMMER_MENU)
        return True

    if state.get("stage") == "ask_name":
        state["name"] = message.text.strip()
        state["stage"] = "ask_gender"
        await message.answer(ask("Gender", "Enter <code>M</code> or <code>F</code> for all accounts."), reply_markup=SPAMMER_MENU)
        return True

    if state.get("stage") == "ask_gender":
        gender = message.text.strip().upper()
        if gender not in ("M", "F"):
            await message.answer(ui.warning("Invalid gender", "Enter <code>M</code> or <code>F</code>."), reply_markup=SPAMMER_MENU)
            return True
        state["gender"] = gender

        state["stage"] = "ask_signup_country"
        await message.answer(ask("Nationality", "Enter the 2–3 letter country code the accounts sign up with, for example <code>US</code>."), reply_markup=SPAMMER_MENU)
        return True

    if state.get("stage") == "ask_signup_country":
        signup_country = message.text.strip().upper()
        if not (2 <= len(signup_country) <= 3):
            await message.answer(ui.warning("Invalid country code", "Enter 2–3 letters, for example <code>US</code>."), reply_markup=SPAMMER_MENU)
            return True
        state["signup_country"] = signup_country
        state["stage"] = "ask_desc"
        await message.answer(ask("Description", "Enter the profile description for all accounts."), reply_markup=SPAMMER_MENU)
        return True

    if state.get("stage") == "ask_desc":
        state["desc"] = message.text.strip()
        state["photos"] = []
        state["stage"] = "ask_photos"
        await message.answer(
            ask(
                "Photos",
                f"Send up to {PHOTO_LIMIT} profile photos, shared by all accounts, one at a time as photos (not files).\n"
                "Tap Done or send /done when finished.",
            ),
            reply_markup=SPAMMER_DONE_PHOTOS,
        )
        return True

    if state.get("stage") == "ask_photos":
        if message.content_type == "photo":
            if len(state["photos"]) >= PHOTO_LIMIT:
                await message.answer(ui.info("Photo limit reached", "Tap Done or send /done to continue."), reply_markup=SPAMMER_DONE_PHOTOS)
                return True
            photo = message.photo[-1]
            file = await message.bot.get_file(photo.file_id)
            file_url = f"https://api.telegram.org/file/bot{message.bot.token}/{file.file_path}"
            async with shared_session() as session:
                async with session.get(file_url) as resp:
                    img_bytes = await resp.read()
            img_url = await meeff_upload_image(img_bytes)
            if img_url:
                state["photos"].append(img_url)
                await message.answer(ui.success(f"Photo {len(state['photos'])}/{PHOTO_LIMIT} uploaded"))
            else:
                await message.answer(ui.failure("Photo upload failed", "Try sending it again."))
            if len(state["photos"]) == PHOTO_LIMIT:
                await message.answer(ui.info("Photo limit reached", "Tap Done or send /done to continue."), reply_markup=SPAMMER_DONE_PHOTOS)
            return True
        else:
            await message.answer(ui.warning("Photo expected", "Send a photo (not a file), or tap Done."), reply_markup=SPAMMER_DONE_PHOTOS)
            return True

    if state.get("stage") == "ask_country":
        cc = message.text.strip().upper()
        if cc == "" or cc == "ALL":
            state["filter_country"] = ""
            state["stage"] = "ask_age_from"
            await message.answer(ask("Minimum age", "Enter the minimum age, for example <code>18</code>."), reply_markup=SPAMMER_MENU)
            return True
        if not (2 <= len(cc) <= 3):
            await message.answer(ui.warning("Invalid country code", SPAMMER_COUNTRY_PROMPT), reply_markup=SPAMMER_MENU)
            return True
        state["filter_country"] = cc
        state["stage"] = "ask_age_from"
        await message.answer(ask("Minimum age", "Enter the minimum age, for example <code>18</code>."), reply_markup=SPAMMER_MENU)
        return True

    if state.get("stage") == "ask_age_from":
        try:
            min_age = int(message.text.strip())
        except ValueError:
            min_age = 0
        if not (14 <= min_age <= 99):
            await message.answer(ui.warning("Invalid minimum age", "Enter a number from 14 to 99."), reply_markup=SPAMMER_MENU)
            return True
        state["filter_min_age"] = min_age
        state["stage"] = "ask_age_to"
        await message.answer(ask("Maximum age", "Enter the maximum age, for example <code>35</code>."), reply_markup=SPAMMER_MENU)
        return True

    if state.get("stage") == "ask_age_to":
        min_age = state["filter_min_age"]
        try:
            max_age = int(message.text.strip())
        except ValueError:
            max_age = 0
        if not (min_age <= max_age <= 99):
            await message.answer(
                ui.warning("Invalid maximum age", f"Enter a number from {min_age} to 99."),
                reply_markup=SPAMMER_MENU,
            )
            return True
        state["filter_max_age"] = max_age
        year = datetime.now().year
        filter_obj = dict(DEFAULT_FILTER)
        filter_obj["filterNationalityCode"] = state["filter_country"] or ""
        filter_obj["filterBirthYearFrom"] = year - max_age
        filter_obj["filterBirthYearTo"] = year - min_age
        state["filter_obj"] = filter_obj
        state["stage"] = "signup_submit"
        signup_msg = await message.answer(ui.working(f"Creating {len(state['emails'])} accounts"))
        accounts = []
        for position, eml in enumerate(state["emails"]):
            if position:
                await asyncio.sleep(ACCOUNT_GAP_SECONDS)
            user_state = {
                "email": eml,
                "password": state["password"],
                "name": state["name"],
                "gender": state["gender"],
                "desc": state["desc"],
                "photos": state["photos"],
                "filters": filter_obj.copy(),
                "signup_country": state.get("signup_country", "US"),
                "device_info": random_device_info(),
            }
            signup_result = await try_signup(user_state)
            if signup_result.get("user", {}).get("_id"):
                initial_login = await signin_with_retry(user_state["email"], user_state["password"], user_state.get("device_info"))
                if initial_login.get("accessToken"):
                    user_state["pending_access_token"] = initial_login["accessToken"]
                accounts.append(user_state)
            else:
                accounts.append(dict(user_state, signup_failed=True, error=signup_result.get("errorMessage", "Registration failed.")))
        state["accounts"] = accounts
        created = [u["email"] for u in accounts if not u.get("signup_failed")]
        failed = [(u["email"], u.get("error")) for u in accounts if u.get("signup_failed")]
        detail = [ui.kv("Created", len(created)), *(f"<code>{ui.esc(e)}</code>" for e in created)]
        if failed:
            detail += ["", ui.kv("Failed", len(failed)), *(f"<code>{ui.esc(e)}</code> — {ui.esc(err)}" for e, err in failed)]
        detail += ["", ui.hint("Verify these emails in your inbox, then tap Verify All.")]
        state["stage"] = "verify"
        state["verified"] = []
        state["not_verified"] = list(created)
        await signup_msg.edit_text(
            ui.success("Accounts created", "\n".join(detail)),
            reply_markup=get_verify_markup(),
        )
        return True

    return False


async def mass_callback_handler(callback: CallbackQuery):
    user_id = callback.from_user.id
    if callback.data == "mass_close":
        mass_states.pop(user_id, None)
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        await callback.answer()
        return True
    state = mass_states.get(user_id)
    if not state:
        return False

    if callback.data == "mass_menu":
        mass_states.pop(user_id, None)
        await callback.message.edit_text(ui.cancelled("Mass sign-up"), reply_markup=None)
        await callback.answer()
        return True

    if callback.data == "mass_photos_done":
        state["stage"] = "ask_country"
        await callback.message.edit_text(ask("Filter country", SPAMMER_COUNTRY_PROMPT), reply_markup=SPAMMER_MENU)
        await callback.answer()
        return True

    if callback.data == "mass_verify_all":
        await callback.answer()
        to_check = state.get("not_verified", [])
        if not to_check and not state.get("verified"):
            to_check = [acc["email"] for acc in state.get("accounts", []) if not acc.get("signup_failed")]
        verified = state.get("verified", [])
        still_unverified = []
        verified_infos = []
        email_to_account = {acc["email"]: acc for acc in state.get("accounts", []) if not acc.get("signup_failed")}
        total = len(to_check)
        DELAY_SECONDS = 30
        for idx, email in enumerate(to_check):
            account = email_to_account[email]

            await callback.message.edit_text(
                f"{ui.working(f'Verifying account {idx + 1}/{total}')}\n\n"
                f"<code>{ui.esc(email)}</code>\n"
                f"{ui.kv('Verified so far', len(verified))}\n"
                f"{ui.kv('Unverified so far', len(still_unverified))}",
                reply_markup=None,
            )
            login_result = await signin_with_retry(account["email"], account["password"], account.get("device_info"), access_token=account.get("pending_access_token"))
            error_code = login_result.get("errorCode")
            access_token = login_result.get("accessToken")
            error_msg = login_failure_reason(login_result)
            if access_token and (not error_code or error_code == ""):
                if email not in verified:
                    await set_token(user_id, access_token, account["name"], email)
                    if account.get("device_info"):
                        await set_device_info(user_id, access_token, account["device_info"])
                    filters = account["filters"]
                    await set_user_filters(user_id, access_token, filters)

                    try:
                        async with shared_session() as _session:
                            async with _session.post(
                                meeff.FILTER_URL,
                                json=filters,
                                headers=meeff.headers(access_token),
                            ) as _resp:
                                if _resp.status != 200:
                                    logger.warning("Filter push failed for %s: %s", email, _resp.status)
                    except Exception as _e:
                        logger.warning("Filter push exception for %s: %s", email, _e)
                    user_data = login_result.get("user")
                    if user_data:
                        user_data["email"] = email
                        user_data["password"] = account["password"]
                        user_data["token"] = access_token
                        info_card = ui.profile_card(user_data)
                        await set_info_card(user_id, access_token, info_card, email)
                        verified_infos.append(info_card)
                    verified.append(email)
            elif error_code in ("EmailVerificationRequired", "NotVerified"):
                still_unverified.append(f"{email} (not verified)")
            else:
                logger.warning("Sign-in failed for %s: %s", email, error_msg)
                still_unverified.append(f"{email} ({error_msg})")

            if idx < total - 1:
                for remaining in range(DELAY_SECONDS, 0, -1):
                    if remaining % 5 == 0:
                        await callback.message.edit_text(
                            f"<b>Account {idx + 1}/{total}</b> — {'✅ verified' if email in verified else '⚠️ unverified'}\n\n"
                            f"<code>{ui.esc(email)}</code>\n"
                            f"{ui.kv('Verified so far', len(verified))}\n"
                            f"{ui.kv('Unverified so far', len(still_unverified))}\n\n"
                            f"{ui.hint(f'Next account in {remaining}s…')}",
                            reply_markup=None,
                        )
                    await asyncio.sleep(1)
        state["verified"] = verified
        state["not_verified"] = [e.split(" ")[0] for e in still_unverified]
        if still_unverified:
            msg = ui.warning(
                "Some accounts are not verified",
                f"{ui.kv('Verified', len(verified))}\n"
                + "".join(f"<code>{ui.esc(e)}</code>\n" for e in verified)
                + f"\n{ui.kv('Unverified', len(still_unverified))}\n"
                + "".join(f"{ui.esc(e)}\n" for e in still_unverified)
                + f"\n{ui.hint('Verify the emails, or tap Resend All to send new links, then tap Verify All again.')}",
            )
            await callback.message.edit_text(
                msg,
                reply_markup=get_verify_markup()
            )
        else:
            msg = ui.success(
                "All accounts verified and saved",
                "\n".join(f"<code>{ui.esc(e)}</code>" for e in verified),
            )
            await callback.message.edit_text(msg, reply_markup=SPAMMER_FINAL_DONE)
            mass_states.pop(user_id, None)
        return True

    if callback.data == "mass_resend_all":
        await callback.answer()
        not_verified = state.get("not_verified", [])
        resend_results = []
        email_to_account = {acc["email"]: acc for acc in state.get("accounts", []) if not acc.get("signup_failed")}
        for email in not_verified:
            account = email_to_account[email]
            login_result = await signin_with_retry(account["email"], account["password"], account.get("device_info"), access_token=account.get("pending_access_token"))
            access_token = login_result.get("accessToken")
            if access_token:

                account["pending_access_token"] = access_token
                resend_result = await resend_verification_email(access_token)
                if resend_result.get("errorCode") in ("", None):
                    resend_results.append(f"✅ <code>{ui.esc(account['email'])}</code>")
                else:
                    resend_results.append(f"❌ <code>{ui.esc(account['email'])}</code> — {ui.api_error(resend_result)}")
            else:
                resend_results.append(f"❌ <code>{ui.esc(account['email'])}</code> — {ui.esc(login_failure_reason(login_result))}")
        await callback.message.edit_text(
            ui.info("Verification emails sent", "\n".join(resend_results) + f"\n\n{ui.hint('Verify the emails, then tap Verify All.')}"),
            reply_markup=get_verify_markup(),
        )
        return True

    if callback.data == "mass_final_done":
        mass_states.pop(user_id, None)
        await callback.message.edit_text(ui.success("Mass sign-up finished", "All accounts have been processed."), reply_markup=None)
        await callback.answer()
        return True

    return False
