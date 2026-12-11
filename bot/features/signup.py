import asyncio

import logging

import aiohttp
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

from bot.core import meeff
from bot import ui
from bot.core.db import set_token, set_info_card, set_user_filters, get_user_filters, set_device_info
from bot.core.devices import random_device_info
from bot.core.net import shared_session

logger = logging.getLogger(__name__)


SIGNUP_MENU = InlineKeyboardMarkup(inline_keyboard=[
    [
        InlineKeyboardButton(text="Sign Up", callback_data="signup_go"),
        InlineKeyboardButton(text="Sign In", callback_data="signin_go")
    ]
])
VERIFY_BUTTON = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="Verify Email", callback_data="signup_verify")]
])
BACK_TO_SIGNUP = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text=ui.BTN_BACK, callback_data="signup_menu")]
])
DONE_PHOTOS = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text=ui.BTN_DONE, callback_data="signup_photos_done")],
    [InlineKeyboardButton(text=ui.BTN_BACK, callback_data="signup_menu")]
])
RESEND_EMAIL_BUTTON = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="Resend Verification Email", callback_data="resend_email_verification")],
    [InlineKeyboardButton(text=ui.BTN_BACK, callback_data="signup_menu")]
])

user_signup_states = {}

MENU_TEXT = ui.panel("Sign up / Sign in", "choose an option")
DEVICE_VERIFY_TEXT = ui.warning(
    "Device verification required",
    "Approve the sign-in notification in the Meeff app on your phone, then tap Verify.",
)
ACCOUNT_CREATED_TEXT = ui.success("Account created", "Verify your email address, then tap Verify.")
PHOTO_LIMIT = 6


def ask_signup(step: str, text: str) -> str:
    return ui.prompt("Sign up", step, text)


def ask_signin(step: str, text: str) -> str:
    return ui.prompt("Sign in", step, text)


def email_not_verified_text(sent: bool = False) -> str:
    lead = "We sent you a verification email. " if sent else ""
    return ui.warning("Email not verified", f"{lead}Open the link in your inbox, then tap Verify.")

DEFAULT_PHOTOS = (
    "https://meeffus.s3.amazonaws.com/profile/2025/06/16/20250616052423006_profile-1.0-bd262b27-1916-4bd3-9f1d-0e7fdba35268.jpg|"
    "https://meeffus.s3.amazonaws.com/profile/2025/06/16/20250616052438006_profile-1.0-349bf38c-4555-40cc-a322-e61afe15aa35.jpg"
)


DEFAULT_FILTER = {
    "filterGenderType": 5,
    "filterBirthYearFrom": 1995,
    "filterBirthYearTo": 2007,
    "filterDistance": 510,
    "filterLanguageCodes": "",
    "filterNationalityBlock": 0,
    "filterNationalityCode": "",
    "filterMinProfileImageCount": 2,
    "filterFaceVerifiedOnly": False,
    "filterRecentlyActiveOnly": False,
    "locale": "en"
}

async def check_email_exists(email):
    url = meeff.CHECK_EMAIL_URL
    payload = {
        "email": email,
        "locale": "en"
    }
    headers = meeff.headers()
    async with shared_session() as session:
        async with session.post(url, json=payload, headers=headers) as resp:
            status = resp.status
            try:
                resp_json = await resp.json()
            except Exception:
                resp_json = {}
            if status == 406 or resp_json.get("errorCode") == "AlreadyInUse":
                return False, resp_json.get("errorMessage", "This email address is already in use.")
            return True, ""

async def signup_callback_handler(callback: CallbackQuery):
    user_id = callback.from_user.id
    state = user_signup_states.get(user_id, {"stage": "menu"})
    if callback.data == "signup_go":
        state["stage"] = "ask_email"
        state["device_info"] = random_device_info()
        user_signup_states[user_id] = state
        await callback.message.edit_text(ask_signup("Email", "Enter the email address for the new account."), reply_markup=BACK_TO_SIGNUP)
        await callback.answer()
        return True
    if callback.data == "signup_menu":
        state["stage"] = "menu"
        await callback.message.edit_text(MENU_TEXT, reply_markup=SIGNUP_MENU)
        await callback.answer()
        return True
    if callback.data == "signin_go":
        state["stage"] = "signin_email"
        state["device_info"] = random_device_info()
        user_signup_states[user_id] = state
        await callback.message.edit_text(ask_signin("Email", "Enter your account email address."), reply_markup=BACK_TO_SIGNUP)
        await callback.answer()
        return True
    if callback.data == "signup_verify":
        creds = state.get("creds")
        if not creds:
            await callback.answer("No sign-up in progress. Start again.", show_alert=True)
            state["stage"] = "menu"
            await callback.message.edit_text(MENU_TEXT, reply_markup=SIGNUP_MENU)
            return True
        await callback.message.edit_text(ui.working("Checking verification"), reply_markup=None)

        login_result = await try_signin(
            creds['email'], creds['password'],
            state.get("device_info"),
            access_token=state.get("pending_access_token"),
        )
        if login_result.get("accessToken") and login_result.get("errorCode") not in ("EmailVerificationRequired", "NotVerified"):
            await store_token_and_show_card(callback.message, login_result, creds, device_info=state.get("device_info"))
        elif login_result.get("errorCode") == "SecuredPendingDevice":
            await callback.message.edit_text(DEVICE_VERIFY_TEXT, reply_markup=VERIFY_BUTTON)
        elif login_result.get("errorCode") in ("NotVerified", "EmailVerificationRequired"):

            if login_result.get("accessToken"):
                state["pending_access_token"] = login_result["accessToken"]
            await callback.message.edit_text(email_not_verified_text(), reply_markup=RESEND_EMAIL_BUTTON)
        else:
            await callback.message.edit_text(ui.failure("Sign in failed", ui.api_error(login_result)), reply_markup=SIGNUP_MENU)
        return True
    if callback.data == "resend_email_verification":
        creds = state.get("creds")
        if not creds or not creds.get("email") or not creds.get("password"):
            await callback.answer("No sign-up in progress. Start again.", show_alert=True)
            return True
        login_result = await try_signin(creds['email'], creds['password'], state.get("device_info"), access_token=state.get("pending_access_token"))
        access_token = login_result.get("accessToken")
        if not access_token:
            await callback.answer("Could not sign in to resend the email. Start again.", show_alert=True)
            return True
        resend_result = await resend_verification_email(access_token)
        if (resend_result.get("errorCode") == "" or resend_result.get("errorCode") is None):
            await callback.message.edit_text(
                ui.success("Verification email sent", "Open the link in your inbox, then tap Verify."),
                reply_markup=VERIFY_BUTTON,
            )
        else:
            await callback.message.edit_text(
                ui.failure("Couldn't resend the email", ui.api_error(resend_result)),
                reply_markup=RESEND_EMAIL_BUTTON,
            )
        await callback.answer()
        return True
    if callback.data == "signup_photos_done":
        state["stage"] = "signup_submit"
        processing_msg = await callback.message.edit_text(ui.working("Creating your account"), reply_markup=None)
        await submit_signup(state, processing_msg)
        return True
    return False

async def submit_signup(state: dict, processing_msg) -> None:
    signup_result = await try_signup(state)
    if signup_result.get("user", {}).get("_id"):
        state["creds"] = {
            "email": state["email"],
            "password": state["password"],
            "name": state["name"],
        }
        state["stage"] = "await_verify"
        initial_login = await try_signin(state["email"], state["password"], state.get("device_info"))
        if initial_login.get("accessToken"):
            state["pending_access_token"] = initial_login["accessToken"]
        await processing_msg.edit_text(ACCOUNT_CREATED_TEXT, reply_markup=VERIFY_BUTTON)
    else:
        state["stage"] = "menu"
        await processing_msg.edit_text(
            ui.failure("Registration failed", ui.api_error(signup_result)), reply_markup=SIGNUP_MENU
        )


async def signup_message_handler(message: Message):
    user_id = message.from_user.id
    if user_id not in user_signup_states:
        return False
    state = user_signup_states[user_id]
    if message.text and message.text.startswith("/"):
        return False


    if state.get("stage") == "ask_email":
        email = message.text.strip()
        ok, msg = await check_email_exists(email)
        if not ok:
            await message.answer(ui.warning("Email unavailable", ui.esc(msg)), reply_markup=BACK_TO_SIGNUP)
            return True
        state["stage"] = "ask_password"
        state["email"] = email
        await message.answer(ask_signup("Password", "Choose a password for the account."), reply_markup=BACK_TO_SIGNUP)
        return True
    if state.get("stage") == "ask_password":
        state["stage"] = "ask_name"
        state["password"] = message.text.strip()
        await message.answer(ask_signup("Name", "Enter the display name."), reply_markup=BACK_TO_SIGNUP)
        return True
    if state.get("stage") == "ask_name":
        state["stage"] = "ask_gender"
        state["name"] = message.text.strip()
        await message.answer(ask_signup("Gender", "Enter <code>M</code> or <code>F</code>."), reply_markup=BACK_TO_SIGNUP)
        return True
    if state.get("stage") == "ask_gender":
        gender = message.text.strip().upper()
        if gender not in ("M", "F"):
            await message.answer(ui.warning("Invalid gender", "Enter <code>M</code> or <code>F</code>."), reply_markup=BACK_TO_SIGNUP)
            return True
        state["stage"] = "ask_signup_country"
        state["gender"] = gender
        await message.answer(ask_signup("Country", "Enter the 2–3 letter country code, for example <code>US</code>."), reply_markup=BACK_TO_SIGNUP)
        return True
    if state.get("stage") == "ask_signup_country":
        signup_country = message.text.strip().upper()
        if not (2 <= len(signup_country) <= 3):
            await message.answer(ui.warning("Invalid country code", "Enter 2–3 letters, for example <code>US</code>."), reply_markup=BACK_TO_SIGNUP)
            return True
        state["signup_country"] = signup_country
        state["stage"] = "ask_desc"
        await message.answer(ask_signup("Description", "Enter the profile description."), reply_markup=BACK_TO_SIGNUP)
        return True
    if state.get("stage") == "ask_desc":
        state["stage"] = "ask_photos"
        state["desc"] = message.text.strip()
        state["photos"] = []
        await message.answer(
            ask_signup(
                "Photos",
                f"Send up to {PHOTO_LIMIT} profile photos, one at a time, as photos (not files).\n"
                "Tap Done or send /done when finished.",
            ),
            reply_markup=DONE_PHOTOS,
        )
        return True
    if state.get("stage") == "ask_photos":
        if message.content_type == "photo":
            if len(state["photos"]) >= PHOTO_LIMIT:
                await message.answer(ui.info("Photo limit reached", "Tap Done or send /done to continue."))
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
                await message.answer(ui.info("Photo limit reached", "Tap Done or send /done to continue."), reply_markup=DONE_PHOTOS)
            return True
        elif message.text and message.text.strip().lower() == "/done":
            state["stage"] = "signup_submit"
            processing_msg = await message.answer(ui.working("Creating your account"))
            await submit_signup(state, processing_msg)
            return True
        else:
            await message.answer(ui.warning("Photo expected", "Send a photo (not a file), or tap Done."), reply_markup=DONE_PHOTOS)
            return True


    if state.get("stage") == "signin_email":
        state["stage"] = "signin_password"
        state["signin_email"] = message.text.strip()
        await message.answer(ask_signin("Password", "Enter your account password."), reply_markup=BACK_TO_SIGNUP)
        return True
    if state.get("stage") == "signin_password":
        email = state["signin_email"]
        password = message.text.strip()
        processing_msg = await message.answer(ui.working("Signing in"))
        login_result = await try_signin(email, password, state.get("device_info"))
        error_code = login_result.get("errorCode")
        access_token = login_result.get("accessToken")

        if access_token and not error_code:

            state["creds"] = {"email": email, "password": password}
            await store_token_and_show_card(processing_msg, login_result, state["creds"], device_info=state.get("device_info"))
            state["stage"] = "menu"

        elif error_code in ("EmailVerificationRequired", "NotVerified"):


            state["creds"] = {"email": email, "password": password}
            if access_token:
                state["pending_access_token"] = access_token

            if access_token:
                await resend_verification_email(access_token)
            state["stage"] = "await_verify"
            await processing_msg.edit_text(email_not_verified_text(sent=bool(access_token)), reply_markup=RESEND_EMAIL_BUTTON)

        elif error_code == "SecuredPendingDevice":
            state["creds"] = {"email": email, "password": password}
            if access_token:
                state["pending_access_token"] = access_token
            state["stage"] = "await_verify"
            await processing_msg.edit_text(DEVICE_VERIFY_TEXT, reply_markup=VERIFY_BUTTON)

        else:
            await processing_msg.edit_text(ui.failure("Sign in failed", ui.api_error(login_result)), reply_markup=SIGNUP_MENU)
            state["stage"] = "menu"
        return True

    return False

async def meeff_upload_image(img_bytes):
    payload = {"category": "profile", "count": 1, "locale": "en"}
    try:
        async with shared_session() as session:
            async with session.post(meeff.UPLOAD_URL, json=payload, headers=meeff.headers()) as resp:
                body = await resp.json(content_type=None)
            upload = ((body.get("data") or {}).get("uploads") or [{}])[0]
            post = upload.get("post") or {}
            s3_url, fields, file_url = post.get("URL"), post.get("Values"), upload.get("fileUrl")
            if not (s3_url and fields and file_url):
                logger.error("Meeff upload: unexpected response: %s", str(body)[:300])
                return None
            form = aiohttp.FormData()
            for key, value in fields.items():
                form.add_field(key, str(value))
            form.add_field("file", img_bytes, filename="photo.jpg", content_type="image/jpeg")
            async with session.post(s3_url, data=form) as s3resp:
                if s3resp.status in (200, 201, 204):
                    return file_url
                logger.error("S3 upload failed: %s %s", s3resp.status, await s3resp.text())
    except Exception as ex:
        logger.error("Photo upload failed: %s", ex)
    return None

async def try_signup(state):
    device_info = state.get("device_info", {})
    if state.get("photos"):
        photos_str = "|".join(state["photos"])
    else:
        photos_str = DEFAULT_PHOTOS
    url = meeff.REGISTER_URL
    payload = {
        "providerId": state["email"],
        "providerToken": state["password"],
        **device_info,
        "name": state["name"],
        "gender": state["gender"],
        "color": "124cd1",
        "birthYear": 2004,
        "birthMonth": 1,
        "birthDay": 2,
        "nationalityCode": state.get("signup_country", "US"),
        "languages": "en,ko,ja,be,uk,ru",
        "levels": "5,1,1,1,1,1",
        "description": state["desc"],
        "photos": photos_str,
        "purpose": "PB000000,PB000002",
        "purposeEtcDetail": "",
        "interest": "IS000001,IS000002,IS000010,IE000009,IE000011,IF000001,IF000012,IF000003,IH000004,IV000001",
        "locale": "en"
    }
    headers = meeff.headers()
    async with shared_session() as session:
        async with session.post(url, json=payload, headers=headers) as resp:
            result = await resp.json(content_type=None)


    user_id_meeff = result.get("user", {}).get("_id")
    if user_id_meeff:
        await accept_tos(user_id_meeff)

    return result


async def accept_tos(meeff_user_id: str):
    url = meeff.tos_url(meeff_user_id)
    payload = {
        "TOS": True,
        "PRIVACY": True,
        "LOCATION": True,
        "MARKETING": True,
        "NIGHT": True,
        "AGE": True,
        "locale": "en"
    }
    headers = meeff.headers()
    try:
        async with shared_session() as session:
            async with session.post(url, json=payload, headers=headers) as resp:
                return await resp.json(content_type=None)
    except Exception as ex:
        logger.error("TOS acceptance failed: %s", ex)
        return {}

async def try_signin(email, password, device_info=None, access_token=None):
    if not device_info:
        device_info = random_device_info()
    url = meeff.LOGIN_URL
    payload = {
        "provider": "email",
        "providerId": email,
        "providerToken": password,
        **device_info,
        "locale": "en"
    }
    headers = meeff.headers(access_token)

    async with shared_session() as session:
        async with session.post(url, json=payload, headers=headers) as resp:
            try:
                result = await resp.json(content_type=None)
            except Exception:
                result = None
            if not isinstance(result, dict):
                result = {"errorCode": f"HTTP{resp.status}", "errorMessage": f"Unexpected response (HTTP {resp.status})."}
            elif resp.status >= 400 and not result.get("errorCode"):
                result["errorCode"] = f"HTTP{resp.status}"
            if result.get("errorCode") == "SecuredPendingDevice":
                pending_device_id = result.get("pendingDeviceId")
                tok = result.get("accessToken")
                if pending_device_id and tok:
                    await verify_pending_device(tok, pending_device_id)
            return result


SIGNIN_ATTEMPTS = 3
KNOWN_LOGIN_ERRORS = ("EmailVerificationRequired", "NotVerified", "SecuredPendingDevice")
SIGNIN_RETRY_SECONDS = 20


def is_rate_limited(result: dict) -> bool:
    text = f"{result.get('errorCode') or ''} {result.get('errorMessage') or result.get('message') or ''}".lower()
    return "rate" in text or "too many" in text or "HTTP429" in text.upper()


def login_failure_reason(result: dict) -> str:
    message = result.get("errorMessage") or result.get("message")
    code = result.get("errorCode")
    if message and code:
        return f"{message} [{code}]"
    return message or (f"Login failed [{code}]" if code else "Login failed (no reason given)")


async def signin_with_retry(email, password, device_info=None, access_token=None):
    result = {}
    for attempt in range(1, SIGNIN_ATTEMPTS + 1):
        result = await try_signin(email, password, device_info, access_token=access_token)
        code = result.get("errorCode")
        if code == "SecuredPendingDevice":
            if result.get("accessToken"):
                access_token = result["accessToken"]
            await asyncio.sleep(2)
        elif is_rate_limited(result):
            logger.warning("Sign-in rate limited for %s (attempt %s)", email, attempt)
            await asyncio.sleep(SIGNIN_RETRY_SECONDS * attempt)
        elif access_token and not result.get("accessToken") and result.get("errorCode") not in KNOWN_LOGIN_ERRORS:
            logger.warning("Sign-in failed with a saved token for %s (%s); retrying without it", email, login_failure_reason(result))
            access_token = None
        else:
            return result
    return result

async def verify_pending_device(access_token, pending_device_id):
    url = meeff.pending_device_url(pending_device_id)
    payload = {"locale": "en"}
    headers = meeff.headers(access_token)
    try:
        async with shared_session() as session:
            async with session.post(url, json=payload, headers=headers) as resp:
                return await resp.json(content_type=None)
    except Exception as ex:
        logger.error("Pending device verification failed: %s", ex)
        return {"errorCode": "unknown", "errorMessage": "The verification request failed."}

async def resend_verification_email(access_token):
    url = meeff.RESEND_VERIFICATION_URL
    payload = {"locale": "en"}
    headers = meeff.headers(access_token)
    async with shared_session() as session:
        async with session.post(url, json=payload, headers=headers) as resp:
            try:
                return await resp.json(content_type=None)
            except Exception:
                return {"errorCode": "unknown", "errorMessage": "No response from the server."}

async def store_token_and_show_card(msg_obj, login_result, creds, device_info=None):
    access_token = login_result.get("accessToken")
    user_data = login_result.get("user")
    email = creds.get("email")
    if access_token:
        user_id = msg_obj.chat.id
        account_name = user_data.get("name") if user_data else creds.get("email")
        await set_token(user_id, access_token, account_name, email)
        if device_info:
            await set_device_info(user_id, access_token, device_info)
        if not await get_user_filters(user_id, access_token):
            await set_user_filters(user_id, access_token, DEFAULT_FILTER)
        if user_data:
            user_data["email"] = creds.get("email")
            user_data["password"] = creds.get("password")
            user_data["token"] = access_token
            text = ui.profile_card(user_data)
            await set_info_card(user_id, access_token, text, email)
            await msg_obj.edit_text(f"{ui.success('Account signed in and saved')}\n\n{text}")
        else:
            await msg_obj.edit_text(
                ui.warning("Signed in, but no profile found", "Verify your email address, then tap Verify."),
                reply_markup=RESEND_EMAIL_BUTTON,
            )
    else:
        await msg_obj.edit_text(ui.failure("Sign in failed", "The account was created but sign-in did not complete."), reply_markup=SIGNUP_MENU)
