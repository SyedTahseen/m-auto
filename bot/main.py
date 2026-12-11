import asyncio
import io
import logging
from logging.handlers import RotatingFileHandler
import os
from collections import defaultdict
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher, Router, types
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.types import BotCommand, InlineKeyboardMarkup
from aiogram.types.callback_query import CallbackQuery
from dotenv import load_dotenv

from bot.core.db import (
    backup_db, close_db, delete_token, get_all_tokens, get_current_account,
    get_device_info, get_info_card, get_tokens, init_db, replace_token,
    restore_db, set_account_active, set_current_account, set_device_info,
    get_explore_location, set_explore_location, set_explore_url, set_token,
    transfer_user_data, update_token_metadata,
)
from bot.core import meeff
from bot.core import telegram as tg
from bot import ui
from bot.core.net import close_session, shared_session
from bot.features.lounge import lounge_command_handler, handle_lounge_callback, send_lounge
from bot.features.chatroom import chatroom_command_handler, handle_chatroom_callback, send_message_to_everyone
from bot.features.unsubscribe import unsubscribe_command_handler, handle_unsubscribe_callback, unsubscribe_everyone
from bot.features.filters import filter_command, set_filter
from bot.features.aio import aio_markup, aio_callback_handler
from bot.features.allcountry import run_all_countries, handle_all_countries_callback
from bot.features.countries import countries_command_handler, countries_message_handler, handle_countries_callback
from bot.features.requests import handle_requests_callback, handle_custom_speed_message
from bot.features.blocklist import (
    blocklist_command, handle_blocklist_callback,
    add_to_permanent_blocklist, is_user_blocked,
)
from bot.features.proxy import apply_saved_proxy, handle_proxy_callback, proxy_command_handler, proxy_message_handler
from bot.features.signup import signup_callback_handler, signup_message_handler
from bot.features.mass import mass_command as start_mass, mass_message_handler, mass_callback_handler
from bot.core.devices import random_device_info

load_dotenv()


API_TOKEN = os.getenv("API_TOKEN")
TEMP_PASSWORD = os.getenv("TEMP_PASSWORD")
ADMIN_USER_IDS: list[int] = [
    int(uid) for uid in os.getenv("ADMIN_USER_IDS", "").split(",") if uid.strip()
]

if not API_TOKEN:
    raise RuntimeError("API_TOKEN is not set in environment.")
if not TEMP_PASSWORD:
    raise RuntimeError("TEMP_PASSWORD is not set in environment.")

LOG_DIR = os.getenv("LOG_DIR", "logs")
os.makedirs(LOG_DIR, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        RotatingFileHandler(os.path.join(LOG_DIR, "bot.log"), maxBytes=5_000_000, backupCount=3, encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)


bot = Bot(token=API_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
bot.session.middleware(tg.RetryAfterMiddleware())
router = Router()
dp = Dispatcher()
dp.update.outer_middleware(tg.slow_update_middleware)


user_states: dict[int, dict] = defaultdict(lambda: {
    "running": False,
    "status_message_id": None,
    "pinned_message_id": None,
    "total_added_friends": 0,
})


restore_pending: set[int] = set()


password_access: dict[int, datetime] = {}


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_USER_IDS


def has_valid_access(user_id: int) -> bool:
    if is_admin(user_id):
        return True
    exp = password_access.get(user_id)
    return exp is not None and exp > datetime.now()


def get_tools_markup() -> InlineKeyboardMarkup:
    return ui.keyboard(
        [
            ui.button("Accounts", "manage_accounts"),
            ui.button("Filters", "settings_filters"),
            ui.button("Blocklist", "settings_blocklist"),
        ],
        [ui.button("Sign Up", "signup_go"), ui.button("Sign In", "signin_go")],
        [ui.button("Proxy", "proxy_open")],
        [ui.button("Backup DB", "db_backup"), ui.button("Restore DB", "db_restore")],
        [ui.button(ui.BTN_BACK, "back_to_start")],
    )


start_markup = ui.keyboard(
    [ui.button("Start Requests", "start"), ui.button("All Countries", "all_countries")],
    [ui.button("Tools", "open_tools")],
)

back_markup = ui.back_markup("back_to_menu")


ACCOUNTS_PAGE_SIZE = 20


def build_accounts_buttons(tokens: list[dict], current_token: str | None, page: int = 0) -> InlineKeyboardMarkup:
    total = len(tokens)
    page_count = max(1, (total + ACCOUNTS_PAGE_SIZE - 1) // ACCOUNTS_PAGE_SIZE)
    page = max(0, min(page, page_count - 1))
    start = page * ACCOUNTS_PAGE_SIZE
    end = start + ACCOUNTS_PAGE_SIZE

    buttons = []
    for i in range(start, min(end, total)):
        token = tokens[i]
        is_current = token["token"] == current_token
        filters = token.get("filters") or {}
        cc = filters.get("filterNationalityCode", "")
        label = token["name"]
        if cc:
            label = f"{label} | {cc}"
        if is_current:
            label = f"✅ {label}"
        active = token.get("active", True)
        buttons.append([
            ui.button(label, f"set_account_{i}_{page}"),
            ui.button("On" if active else "Off", f"toggle_account_{i}_{page}"),
            ui.button("View", f"view_account_{i}_{page}"),
            ui.button("Delete", f"delete_account_{i}_{page}"),
        ])

    if page_count > 1:
        nav_row = []
        if page > 0:
            nav_row.append(ui.button("‹ Previous", f"accounts_page_{page - 1}"))
        nav_row.append(ui.button(f"Page {page + 1}/{page_count}", "accounts_noop"))
        if page < page_count - 1:
            nav_row.append(ui.button("Next ›", f"accounts_page_{page + 1}"))
        buttons.append(nav_row)

    buttons.append([ui.button(ui.BTN_BACK, "back_to_menu")])
    return ui.keyboard(*buttons)


async def _show_accounts(message, user_id: int, page: int = 0) -> None:
    tokens = await get_all_tokens(user_id)
    current_token = await get_current_account(user_id)
    if not tokens:
        await message.edit_text(
            ui.info("No accounts yet", "Send a token in this chat to add one."),
            reply_markup=back_markup,
        )
    else:
        total = len(tokens)
        await message.edit_text(
            f"{ui.panel('Accounts', f'{total} total, oldest first')}\n\n{ui.hint('Tap an account to make it active.')}",
            reply_markup=build_accounts_buttons(tokens, current_token, page),
        )


@router.message(Command("password"))
async def password_command(message: types.Message) -> None:
    user_id = message.chat.id
    args = message.text.strip().split()
    if len(args) < 2:
        await message.reply(ui.usage("password", "password"))
        return
    if args[1] == TEMP_PASSWORD:
        password_access[user_id] = datetime.now() + timedelta(hours=1)
        await message.reply(ui.success("Access granted", "Valid for one hour."))
        try:
            await bot.delete_message(chat_id=user_id, message_id=message.message_id)
        except Exception:
            pass
    else:
        await message.reply(ui.failure("Incorrect password"))


@router.message(Command("start"))
async def start_command(message: types.Message) -> None:
    if not has_valid_access(message.chat.id):
        await message.reply(ui.NOT_AUTHORIZED)
        return
    state = user_states[message.chat.id]
    status = await message.answer(ui.WELCOME, reply_markup=start_markup)
    state["status_message_id"] = status.message_id
    state["pinned_message_id"] = None


@router.message(Command("tools"))
async def tools_command(message: types.Message) -> None:
    if not has_valid_access(message.chat.id):
        await message.reply(ui.NOT_AUTHORIZED)
        return
    await message.answer(ui.panel("Tools"), reply_markup=get_tools_markup())


@router.message(Command("chatroom"))
async def chatroom_command(message: types.Message) -> None:
    await chatroom_command_handler(message, has_valid_access, get_current_account, get_tokens, user_states)


@router.message(Command("skip"))
async def unsubscribe_command(message: types.Message) -> None:
    await unsubscribe_command_handler(message, has_valid_access, get_current_account, get_tokens, user_states)


@router.message(Command("lounge"))
async def lounge_command(message: types.Message) -> None:
    await lounge_command_handler(message, has_valid_access, get_current_account, user_states)


@router.message(Command("invoke"))
async def invoke_command(message: types.Message) -> None:
    user_id = message.chat.id
    if not has_valid_access(user_id):
        await message.reply(ui.NOT_AUTHORIZED)
        return
    tokens = await get_tokens(user_id)
    if not tokens:
        await message.reply(ui.NO_ACCOUNTS)
        return

    disabled: list[dict] = []

    async with shared_session() as session:
        for token_obj in tokens:
            headers = meeff.headers(token_obj["token"], json_body=False)
            try:
                async with session.get(meeff.VIBEMEET_COUNT_URL, params={"locale": "en"}, headers=headers) as resp:
                    result = await resp.json(content_type=None)
                    if result.get("errorCode") == "AuthRequired":
                        disabled.append(token_obj)
            except Exception as e:
                logger.error("Error checking token %s: %s", token_obj.get("name"), e)
                disabled.append(token_obj)

    if disabled:
        for token_obj in disabled:
            await delete_token(user_id, token_obj["token"])
        names = "\n".join(
            ui.esc(f"{t['name']} ({t['email']})" if t.get("email") else t["name"])
            for t in disabled
        )
        await message.reply(ui.success(f"Removed {len(disabled)} disabled account(s)", names))
    else:
        await message.reply(ui.success("All accounts are working"))


@router.message(Command("add"))
async def add_person_command(message: types.Message) -> None:
    user_id = message.chat.id
    if not has_valid_access(user_id):
        await message.reply(ui.NOT_AUTHORIZED)
        return
    args = message.text.strip().split()
    if len(args) < 2:
        await message.reply(ui.usage("add", "person_id"))
        return
    person_id = args[1]
    token = await get_current_account(user_id)
    if not token:
        await message.reply(ui.NO_ACTIVE_ACCOUNT)
        return
    try:
        async with shared_session() as session:
            _, data = await meeff.like(session, meeff.headers(token), person_id)
        if data.get("errorCode") == "LikeExceeded":
            await message.reply(ui.QUOTA_REACHED)
        elif data.get("errorCode"):
            await message.reply(ui.failure("Couldn't add person", ui.api_error(data)))
        else:
            await message.reply(ui.success("Person added", ui.kv("ID", person_id, code=True)))
    except Exception as e:
        logger.error("Error adding person: %s", e)
        await message.reply(ui.failure("Couldn't add person", "An unexpected error occurred."))


@router.message(Command("location"))
async def location_command(message: types.Message) -> None:
    user_id = message.chat.id
    if not has_valid_access(user_id):
        await message.reply(ui.NOT_AUTHORIZED)
        return
    args = message.text.replace(",", " ").split()[1:]
    if not args:
        current = await get_explore_location(user_id)
        if current:
            await message.reply(f"{ui.kv('Location', f'{current[0]}, {current[1]}')}\n\n{ui.usage('location', 'lat', 'lng')}")
        else:
            await message.reply(ui.NO_LOCATION)
        return
    try:
        lat, lng = float(args[0]), float(args[1])
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            raise ValueError
    except (ValueError, IndexError):
        await message.reply(ui.warning("Invalid location", f"Latitude must be -90 to 90 and longitude -180 to 180.\n\n{ui.usage('location', 'lat', 'lng')}"))
        return
    await set_explore_location(user_id, lat, lng)
    await message.reply(ui.success("Location saved", ui.kv("Location", f"{lat}, {lng}")))


@router.message(Command("proxy"))
async def proxy_command(message: types.Message) -> None:
    if not has_valid_access(message.chat.id):
        await message.reply(ui.NOT_AUTHORIZED)
        return
    if not is_admin(message.chat.id):
        await message.reply(ui.ADMINS_ONLY)
        return
    await proxy_command_handler(message)


@router.message(Command("block"))
async def blockadd_command(message: types.Message) -> None:
    user_id = message.chat.id
    if not has_valid_access(user_id):
        await message.reply(ui.NOT_AUTHORIZED)
        return
    args = message.text.strip().split()
    if len(args) < 2:
        await message.reply(ui.usage("block", "user_id"))
        return
    block_id = args[1]
    if await is_user_blocked(user_id, block_id):
        await message.reply(ui.info("Already blocked", ui.kv("User", block_id, code=True)))
        return
    await add_to_permanent_blocklist(user_id, block_id)
    await message.reply(ui.success("User blocked permanently", ui.kv("User", block_id, code=True)))


@router.message(Command("aio"))
async def aio_command(message: types.Message) -> None:
    if not has_valid_access(message.chat.id):
        await message.reply(ui.NOT_AUTHORIZED)
        return
    await message.answer(ui.panel("All-in-One"), reply_markup=aio_markup)


@router.message(Command("countries"))
async def countries_cmd(message: types.Message) -> None:
    if not has_valid_access(message.chat.id):
        await message.reply(ui.NOT_AUTHORIZED)
        return
    await countries_command_handler(message)


@router.message(Command("mass"))
async def mass_command(message: types.Message) -> None:
    await start_mass(message)


@router.message(Command("transfer"))
async def transfer_command(message: types.Message) -> None:
    if not is_admin(message.chat.id):
        await message.reply(ui.ADMINS_ONLY)
        return
    args = message.text.strip().split()
    if len(args) < 2:
        await message.reply(ui.usage("transfer", "destination_user_id"))
        return
    try:
        to_user_id = int(args[1])
    except ValueError:
        await message.reply(ui.warning("Invalid user ID", "The destination must be a numeric Telegram user ID."))
        return
    from_user_id = message.chat.id
    if to_user_id == from_user_id:
        await message.reply(ui.warning("Invalid destination", "You cannot transfer data to yourself."))
        return
    await transfer_user_data(from_user_id, to_user_id)
    await message.reply(ui.success("Data transferred", ui.kv("To user", to_user_id, code=True)))


@router.message(Command("assign"))
async def assign_command(message: types.Message) -> None:
    user_id = message.chat.id
    if not has_valid_access(user_id):
        await message.reply(ui.NOT_AUTHORIZED)
        return
    tokens = await get_tokens(user_id)
    if not tokens:
        await message.reply(ui.warning("No enabled accounts", "Turn one on in Tools → Accounts."))
        return

    results: list[str] = []
    status = await message.reply(ui.working(f"Refreshing {len(tokens)} account(s)"))
    async with shared_session() as session:
        for idx, token_info in enumerate(tokens):
            old_token = token_info["token"]
            account_name = token_info.get("name", ui.default_account_name(idx))
            await status.edit_text(f"{ui.working('Refreshing tokens')}\n\n{ui.kv(f'{idx + 1}/{len(tokens)}', account_name)}")

            try:
                async with session.post(
                    meeff.INIT_URL,
                    json={"platform": "android", "version": meeff.APP_VERSION, "locale": "en"},
                    headers=meeff.headers(),
                ) as resp:
                    await resp.text()
            except Exception as e:
                logger.warning("init call failed for %s: %s", account_name, e)


            stored_device = await get_device_info(user_id, old_token)
            device = stored_device or random_device_info()
            device_payload = {**device, "appVersion": meeff.APP_VERSION, "locale": "en"}

            j: dict = {}
            try:
                async with session.post(
                    meeff.LOGIN_URL,
                    json=device_payload, headers=meeff.headers(old_token),
                ) as resp:
                    j = await resp.json(content_type=None)
            except Exception as e:
                logger.error("login failed for %s: %s", account_name, e)
                j = {"errorMessage": str(e)}

            new_token = j.get("accessToken")
            if new_token:
                try:
                    await replace_token(user_id, old_token, new_token)
                    await update_token_metadata(
                        user_id, new_token,
                        name=account_name,
                        email=token_info.get("email"),
                    )
                    await set_device_info(user_id, new_token, device)
                    results.append(f"✅ {ui.esc(account_name)}")
                except Exception as e:
                    logger.error("Failed to save new token for %s: %s", account_name, e)
                    results.append(f"❌ {ui.esc(account_name)} — could not save the new token")
            else:
                err = j.get("errorCode") or j.get("errorMessage") or "unknown error"
                results.append(f"❌ {ui.esc(account_name)} — {ui.esc(err)}")

            await asyncio.sleep(1)

    await status.edit_text(ui.success("Token refresh complete", "\n".join(results)))


@router.message()
async def handle_main_message(message: types.Message) -> None:
    user_id = message.from_user.id
    state = user_states[user_id]


    if user_id in restore_pending and message.document:
        restore_pending.discard(user_id)
        doc = message.document
        if not (doc.file_name or "").endswith(".db"):
            await message.reply(ui.warning("Restore cancelled", "The file must be a <code>.db</code> backup."))
            return
        status_msg = await message.reply(ui.working("Restoring database"))
        try:
            file_info = await bot.get_file(doc.file_id)
            buf = io.BytesIO()
            await bot.download_file(file_info.file_path, buf)
            await restore_db(buf.getvalue())
            await apply_saved_proxy()
            await status_msg.edit_text(ui.success("Database restored"))
        except ValueError as e:
            await status_msg.edit_text(ui.failure("Invalid file", ui.esc(e)))
        except Exception as e:
            await status_msg.edit_text(ui.failure("Restore failed", ui.esc(e)))
        return

    if await proxy_message_handler(message, is_admin(user_id)):
        return
    if await countries_message_handler(message):
        return
    if await mass_message_handler(message):
        return
    if await signup_message_handler(message):
        return

    if state.get("awaiting_custom_speed"):
        if message.text and message.text.strip().lower() == "/cancel":
            state.pop("awaiting_custom_speed", None)
            state.pop("pending_speed_mode", None)
            await message.reply(ui.cancelled("Custom speed"))
            return
        await handle_custom_speed_message(message, state, bot, get_tokens, get_current_account)
        return


    if message.text and message.text.startswith("/"):
        return

    if not has_valid_access(user_id):
        return

    if not message.text:
        await message.reply(ui.warning("Token required", "Send your account token as text."))
        return

    text = message.text.strip()


    if text.startswith(meeff.EXPLORE_URL_PREFIX):
        await set_explore_url(user_id, text)
        found = meeff.location_from_url(text)
        if found:
            await message.reply(ui.success("Explore URL saved", ui.kv("Location", f"{found[0]}, {found[1]}")))
        else:
            await message.reply(ui.warning(
                "Explore URL saved without a location",
                f"Set one with {ui.cmd('location', 'lat', 'lng')}.",
            ))
        return


    parts = text.split(" ")
    token = parts[0]
    if len(token) < 10:
        await message.reply(ui.warning("Invalid token", "The token looks too short. Check it and try again."))
        return


    try:
        async with shared_session() as session:
            async with session.get(
                meeff.VIBEMEET_COUNT_URL,
                params={"locale": "en"}, headers=meeff.headers(token, json_body=False),
            ) as resp:
                result = await resp.json(content_type=None)
        if result.get("errorCode") == "AuthRequired":
            await message.reply(ui.failure("Token rejected", "It is invalid or the account is disabled."))
            return
    except Exception as e:
        logger.error("Error verifying token: %s", e)
        await message.reply(ui.failure("Couldn't verify the token", "Try again in a moment."))
        return

    existing_tokens = await get_tokens(user_id)
    account_name = " ".join(parts[1:]) if len(parts) > 1 else ui.default_account_name(len(existing_tokens))
    await set_token(user_id, token, account_name)
    await message.reply(ui.success("Token saved", ui.kv("Account", account_name)))


@router.callback_query()
async def callback_handler(callback_query: CallbackQuery) -> None:
    user_id = callback_query.from_user.id
    state = user_states[user_id]

    if not has_valid_access(user_id):
        await callback_query.answer(ui.NOT_AUTHORIZED)
        return


    if await mass_callback_handler(callback_query):
        return
    if await signup_callback_handler(callback_query):
        return
    if (callback_query.data or "").startswith(("mass_", "signup_", "signin_")):
        await callback_query.answer(ui.SESSION_EXPIRED)
        try:
            await callback_query.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        return
    if await handle_blocklist_callback(callback_query):
        return
    if await handle_unsubscribe_callback(callback_query, state, bot, user_id, get_current_account, get_tokens, unsubscribe_everyone):
        return
    if await handle_chatroom_callback(callback_query, state, bot, user_id, get_current_account, get_tokens, send_message_to_everyone):
        return
    if await handle_lounge_callback(callback_query, state, bot, user_id, get_current_account, get_tokens, send_lounge):
        return
    if await handle_proxy_callback(callback_query, is_admin(user_id)):
        return
    if callback_query.data.startswith("aio_"):
        await aio_callback_handler(callback_query)
        return
    if await handle_countries_callback(callback_query):
        return
    if await handle_all_countries_callback(
        callback_query, state, bot, user_id, get_current_account, get_tokens,
        set_current_account, run_all_countries, start_markup,
    ):
        return
    if await handle_requests_callback(
        callback_query, state, bot, user_id, get_current_account, get_tokens,
        set_current_account, start_markup,
    ):
        return

    if callback_query.data.startswith("filter_"):
        await set_filter(callback_query)
        return

    data = callback_query.data


    if data == "manage_accounts":
        await _show_accounts(callback_query.message, user_id)
        await callback_query.answer()

    elif data == "accounts_noop":
        await callback_query.answer()

    elif data.startswith("accounts_page_"):
        page = int(data.split("_")[-1])
        await _show_accounts(callback_query.message, user_id, page)
        await callback_query.answer()

    elif data.startswith("set_account_"):
        index, page = (int(x) for x in data.split("_")[-2:])
        tokens = await get_all_tokens(user_id)
        if index >= len(tokens):
            await callback_query.answer(ui.INVALID_ACCOUNT)
            return
        if not tokens[index].get("active", True):
            await callback_query.answer("This account is off. Turn it on first.")
            return
        await set_current_account(user_id, tokens[index]["token"])
        await _show_accounts(callback_query.message, user_id, page)
        await callback_query.answer()

    elif data.startswith("delete_account_"):
        index, page = (int(x) for x in data.split("_")[-2:])
        tokens = await get_all_tokens(user_id)
        if index >= len(tokens):
            await callback_query.answer(ui.INVALID_ACCOUNT)
            return
        await delete_token(user_id, tokens[index]["token"])
        await callback_query.answer("Account deleted.")
        await _show_accounts(callback_query.message, user_id, page)

    elif data.startswith("toggle_account_"):
        index, page = (int(x) for x in data.split("_")[-2:])
        tokens = await get_all_tokens(user_id)
        if index >= len(tokens):
            await callback_query.answer(ui.INVALID_ACCOUNT)
            return
        current_status = tokens[index].get("active", True)
        await set_account_active(user_id, tokens[index]["token"], not current_status)
        await _show_accounts(callback_query.message, user_id, page)
        await callback_query.answer()

    elif data.startswith("view_account_"):
        index, page = (int(x) for x in data.split("_")[-2:])
        tokens = await get_all_tokens(user_id)
        if index >= len(tokens):
            await callback_query.answer(ui.INVALID_ACCOUNT)
            return
        info_card = await get_info_card(user_id, tokens[index]["token"])
        if info_card:
            await callback_query.message.answer(info_card, disable_web_page_preview=False)
            await callback_query.answer()
        else:
            await callback_query.answer("No profile card saved for this account.")


    elif data in ("back_to_menu", "open_tools"):
        await ui.safe_edit(
            bot, callback_query.message.chat.id, callback_query.message.message_id,
            ui.panel("Tools"), get_tools_markup(),
        )
        await callback_query.answer()

    elif data == "back_to_start":
        await ui.safe_edit(
            bot, callback_query.message.chat.id, callback_query.message.message_id,
            ui.WELCOME, start_markup,
        )
        await callback_query.answer()


    elif data == "settings_filters":
        await filter_command(callback_query.message, edit=True)
        await callback_query.answer()

    elif data == "settings_blocklist":
        await blocklist_command(callback_query, edit=True)


    elif data == "db_backup":
        if not is_admin(user_id):
            await callback_query.answer(ui.ADMINS_ONLY, show_alert=True)
            return
        await callback_query.answer("Creating backup…")
        try:
            from aiogram.types import BufferedInputFile
            db_bytes = await backup_db()
            filename = f"meeff_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.db"
            await callback_query.message.answer_document(
                BufferedInputFile(db_bytes, filename=filename),
                caption=ui.success(
                    "Database backup",
                    f"{ui.kv('Size', f'{len(db_bytes) // 1024} KB')}\n"
                    f"{ui.hint('Send this file back after tapping Restore DB to restore it.')}",
                ),
            )
        except Exception as e:
            await callback_query.message.answer(ui.failure("Backup failed", ui.esc(e)))

    elif data == "db_restore":
        if not is_admin(user_id):
            await callback_query.answer(ui.ADMINS_ONLY, show_alert=True)
            return
        restore_pending.add(user_id)
        await callback_query.answer()
        await callback_query.message.answer(ui.warning(
            "Restore mode",
            "Send your <code>.db</code> backup file now.\n"
            "This will <b>completely replace</b> the current database.",
        ))

    else:
        await callback_query.answer()


async def set_bot_commands() -> None:
    commands = [
        BotCommand(command="start",     description="Open the main menu"),
        BotCommand(command="tools",     description="Open tools: accounts, filters, blocklist"),
        BotCommand(command="aio",       description="Open all-in-one quick actions"),
        BotCommand(command="lounge",    description="Message everyone in the lounge"),
        BotCommand(command="chatroom",  description="Message everyone in your chatrooms"),
        BotCommand(command="skip",      description="Unsubscribe from all chatrooms"),
        BotCommand(command="proxy",     description="Manage the proxy for Meeff requests (admin)"),
        BotCommand(command="location",  description="Set the location Explore searches from"),
        BotCommand(command="add",       description="Add a person by ID"),
        BotCommand(command="block",     description="Permanently block a user by ID"),
        BotCommand(command="countries", description="Manage the country filter"),
        BotCommand(command="mass",      description="Create multiple accounts"),
        BotCommand(command="invoke",    description="Remove disabled accounts"),
        BotCommand(command="assign",    description="Refresh tokens for all accounts"),
        BotCommand(command="password",  description="Enter the access password"),
        BotCommand(command="transfer",  description="Transfer data to another user (admin)"),
    ]
    await bot.set_my_commands(commands)


async def main() -> None:
    await init_db()
    await apply_saved_proxy()
    await set_bot_commands()
    dp.include_router(router)
    lag_task = asyncio.create_task(tg.monitor_loop_lag())
    try:
        logger.info("Bot starting…")
        await dp.start_polling(bot)
    finally:
        lag_task.cancel()
        await close_session()
        await close_db()
        logger.info("Bot stopped.")

