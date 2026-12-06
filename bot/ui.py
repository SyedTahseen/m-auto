
import html
import logging
from datetime import datetime, timezone

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from dateutil import parser as dateutil_parser


logger = logging.getLogger(__name__)


def esc(value) -> str:
    return html.escape(str(value))


BTN_CURRENT = "Current Account"
BTN_ALL = "All Accounts"
BTN_CONFIRM = "Confirm"
BTN_CANCEL = "Cancel"
BTN_BACK = "Back"
BTN_DONE = "Done"
BTN_STOP = "Stop Requests"


def button(text: str, callback_data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=callback_data)


def keyboard(*rows: list[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[list(r) for r in rows])


def scope_markup(prefix: str) -> InlineKeyboardMarkup:
    return keyboard(
        [button(BTN_CURRENT, f"{prefix}_current"), button(BTN_ALL, f"{prefix}_all")],
        [button(BTN_CANCEL, f"{prefix}_cancel")],
    )


def confirm_markup(prefix: str) -> InlineKeyboardMarkup:
    return keyboard(
        [button(BTN_CONFIRM, f"{prefix}_confirm")],
        [button(BTN_CANCEL, f"{prefix}_cancel")],
    )


def back_markup(callback_data: str) -> InlineKeyboardMarkup:
    return keyboard([button(BTN_BACK, callback_data)])


def stop_markup(callback_data: str) -> InlineKeyboardMarkup:
    return keyboard([button(BTN_STOP, callback_data)])


NOT_AUTHORIZED = "You are not authorized to use this bot."
ADMINS_ONLY = "Admins only."
NO_ACCOUNTS = "No accounts found. Please add an account first."
NO_ACTIVE_ACCOUNT = "No active account found. Please select one in Tools → Accounts first."
INVALID_ACCOUNT = "Invalid account."
PROCESSING = "Processing…"
CANCELLED = "Cancelled."
NOTHING_TO_CONFIRM = "Nothing to confirm."
ALREADY_RUNNING = "Another process is already running."
NOT_RUNNING = "Nothing is running."
STOPPING = "Stopping…"
STOPPED = "Stopped."
WELCOME = "Welcome! Choose an action below."
TAP_STOP = "Processing… tap Stop to interrupt."

NO_LOCATION = (
    "⚠️ <b>No location set.</b>\n\n"
    "Send <code>/location &lt;lat&gt; &lt;lng&gt;</code> to continue, "
    "for example <code>/location 41.0095 -73.8628</code>.\n"
    "Or paste your Explore URL in chat if it contains your location."
)

QUOTA_REACHED = "⏳ Daily request quota reached. Please wait until tomorrow."
NO_MORE_USERS = "✅ No more users available right now."


def account_logged_out(name: str) -> str:
    return (
        "⚠️ <b>Account logged out.</b>\n\n"
        f"<b>{esc(name)}</b> session has expired. Please re-login and update the token."
    )


def panel(title: str, prompt: str = "choose an option") -> str:
    return f"<b>{esc(title)}</b> — {prompt}:"


def usage(command: str, *args: str) -> str:
    return "Usage: /" + " ".join([command, *(f"<{a}>" for a in args)])


def cancelled(what: str) -> str:
    return f"{what} cancelled."


def account_status(name: str, text: str) -> str:
    return f"<b>Account:</b> {esc(name)}\n{text}"


def accounts_line(names) -> str:
    return "<b>Accounts:</b> " + ", ".join(esc(n) for n in names)


def confirm_all_text(action: str, names) -> str:
    return (
        f"You chose to {action} for all accounts:\n"
        f"{accounts_line(names)}\n\n"
        "Press Confirm to proceed."
    )


def multi_summary(total_accounts: int, headline: str, per_account) -> str:
    return (
        f"<b>Total Accounts:</b> {total_accounts}\n"
        f"{headline}\n"
        f"({' | '.join(str(x) for x in per_account)})"
    )


def status_header(label: str, account: str | None = None) -> str:
    head = f"<b>[ {esc(label)} ]</b>"
    return f"{head} — {esc(account)}" if account else head


def tree(items: list[tuple[str, object]]) -> str:
    lines = []
    for i, (name, value) in enumerate(items):
        glyph = "└" if i == len(items) - 1 else "├"
        lines.append(f"{glyph} {name}: {value}")
    return "\n".join(lines)


def progress_text(label: str | None, items: list[tuple[str, object]]) -> str:
    body = tree(items)
    return f"<b>Account:</b> {esc(label)}\n{body}" if label else body


def time_ago(dt_str: str | None) -> str:
    if not dt_str:
        return "N/A"
    try:
        diff = datetime.now(timezone.utc) - dateutil_parser.isoparse(dt_str)
        minutes = int(diff.total_seconds() // 60)
        if minutes < 1:
            return "just now"
        if minutes < 60:
            return f"{minutes} min ago"
        hours = minutes // 60
        if hours < 24:
            return f"{hours} hr ago"
        return f"{hours // 24} day(s) ago"
    except Exception:
        return "unknown"


async def safe_edit(bot, chat_id, message_id, text, reply_markup=None, parse_mode="HTML") -> None:
    try:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=message_id, text=text,
            reply_markup=reply_markup, parse_mode=parse_mode,
        )
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            logger.warning("safe_edit: %s", e)
    except Exception as e:
        logger.warning("safe_edit unexpected: %s", e)
