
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
BTN_CLOSE = "Close"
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


ICONS = {"success": "✅", "error": "❌", "warning": "⚠️", "info": "ℹ️", "wait": "⏳"}


def notice(kind: str, title: str, detail: str = "") -> str:
    head = f"{ICONS[kind]} <b>{esc(title)}</b>"
    return f"{head}\n\n{detail}" if detail else head


def success(title: str, detail: str = "") -> str:
    return notice("success", title, detail)


def failure(title: str, detail: str = "") -> str:
    return notice("error", title, detail)


def warning(title: str, detail: str = "") -> str:
    return notice("warning", title, detail)


def info(title: str, detail: str = "") -> str:
    return notice("info", title, detail)


def working(text: str) -> str:
    return f"{ICONS['wait']} <b>{esc(text)}…</b>"


def panel(title: str, prompt: str = "choose an option") -> str:
    return f"<b>{esc(title)}</b> — {prompt}:"


def prompt(flow: str, step: str, text: str, hint: str = "") -> str:
    body = f"<b>{esc(flow)}</b> · {esc(step)}\n\n{text}"
    return f"{body}\n\n<i>{hint}</i>" if hint else body


def badge(enabled: bool) -> str:
    return "🟢 ON" if enabled else "🔴 OFF"


def status_panel(title: str, rows: list[str], note: str = "", enabled: bool | None = None) -> str:
    head = f"<b>{esc(title)}</b>" + (f"  {badge(enabled)}" if enabled is not None else "")
    parts = [head]
    if rows:
        parts.append("\n".join(rows))
    if note:
        parts.append(hint(note))
    return "\n\n".join(parts)


def hint(text: str) -> str:
    return f"<i>{text}</i>"


def kv(label: str, value, *, code: bool = False) -> str:
    shown = f"<code>{esc(value)}</code>" if code else esc(value)
    return f"<b>{esc(label)}:</b> {shown}"


def cmd(command: str, *args: str) -> str:
    parts = [f"/{command}", *(f"<{a}>" for a in args)]
    return f"<code>{esc(' '.join(parts))}</code>"


def usage(command: str, *args: str) -> str:
    return f"<b>Usage:</b> {cmd(command, *args)}"


def api_error(data, default: str = "Something went wrong.") -> str:
    message = data.get("errorMessage") if isinstance(data, dict) else None
    return esc(message or default)


def message_required(command: str) -> str:
    return warning(
        "Message required",
        f"{usage(command, 'message')}\n{hint('Separate several messages with commas.')}",
    )


def scope_prompt(title: str, messages: list[str] | None = None) -> str:
    text = panel(title, "choose accounts")
    if messages:
        text += "\n\n" + "\n".join(kv("Message", m) for m in messages)
    return text


def cancelled(what: str) -> str:
    return f"{what} cancelled."


def tag(text: str) -> str:
    return f" <b>({text})</b>"


TAG_QUOTA = "⏳ Quota reached"
TAG_NO_MORE = "✅ No more users"
TAG_LOGGED_OUT = "🔒 Logged out"

NOT_AUTHORIZED = "You are not authorized to use this bot."
ADMINS_ONLY = "This action is for admins only."
NO_ACCOUNTS = "No accounts found. Add an account first."
NO_ACTIVE_ACCOUNT = "No active account. Select one in Tools → Accounts."
INVALID_ACCOUNT = "Invalid account."
PROCESSING = "Processing…"
CANCELLED = "Cancelled."
NOTHING_TO_CONFIRM = "Nothing to confirm."
STALE_SELECTION = "This selection is no longer valid."
SESSION_EXPIRED = "This session has expired. Start again from the command."
ALREADY_RUNNING = "A task is already running."
NOT_RUNNING = "Nothing is running."
STOPPING = "Stopping…"
STOPPED = "Stopped."
WELCOME = panel("Main menu", "choose an action")
TAP_STOP = "Tap Stop to interrupt."

NO_LOCATION = warning(
    "No location set",
    f"Send {cmd('location', 'lat', 'lng')} to continue, for example "
    "<code>/location 41.0095 -73.8628</code>.\n"
    "You can also paste an Explore URL that contains your location.",
)
QUOTA_REACHED = warning("Daily quota reached", "Try again tomorrow.")
NO_MORE_USERS = info("No more users", "Nothing is available right now. Try again later.")


def account_logged_out(name: str) -> str:
    return warning("Account logged out", f"<b>{esc(name)}</b> has an expired session. Sign in again and update the token.")


def default_account_name(index: int) -> str:
    return f"Account {index + 1}"


def account_status(name: str, text: str) -> str:
    return f"<b>Account:</b> {esc(name)}\n{text}"


def accounts_line(names) -> str:
    return "<b>Accounts:</b> " + ", ".join(esc(n) for n in names)


def confirm_all_text(action: str, names) -> str:
    return (
        f"<b>Confirm</b> — {esc(action)} on all accounts\n\n"
        f"{accounts_line(names)}\n\n"
        "Tap Confirm to proceed."
    )


def multi_summary(total_accounts: int, headline: str, per_account) -> str:
    return (
        f"<b>Total accounts:</b> {total_accounts}\n"
        f"{headline}\n"
        f"({' | '.join(str(x) for x in per_account)})"
    )


STATE_ICONS = {"running": "▶️", "done": "✅", "stopped": "⏹"}


def status_header(state: str, account: str | None = None) -> str:
    key = state.lower()
    head = f"{STATE_ICONS.get(key, '•')} <b>{esc(key.capitalize())}</b>"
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


def profile_card(user: dict) -> str:
    def value(key: str) -> str:
        raw = user.get(key)
        return "—" if raw in (None, "") else str(raw)

    height = value("height")
    if "|" in height:
        number, unit = height.split("|", 1)
        height = f"{number.strip()} {unit.strip()}"
    distance = f"{value('distance')} km" if user.get("distance") not in (None, "") else "—"
    languages = ", ".join(user.get("languageCodes") or []) or "—"
    photos = " · ".join(
        f"<a href='{esc(url)}'>Photo {i}</a>" for i, url in enumerate(user.get("photoUrls") or [], 1)
    ) or "—"
    lines = [
        kv("Name", value("name")),
        kv("ID", value("_id"), code=True),
        kv("Nationality", value("nationalityCode")),
        kv("Height", height),
        kv("Description", value("description")),
        kv("Birth year", value("birthYear")),
        kv("Platform", value("platform")),
        kv("Profile score", value("profileScore")),
        kv("Distance", distance),
        kv("Languages", languages),
        f"<b>Last active:</b> {time_ago(user.get('recentAt'))}",
        f"<b>Photos:</b> {photos}",
    ]
    for key, label in (("email", "Email"), ("password", "Password"), ("token", "Token")):
        if key in user:
            lines.append(kv(label, user[key], code=True))
    return "\n".join(lines)


def time_ago(dt_str: str | None) -> str:
    if not dt_str:
        return "—"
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
        return f"{hours // 24} d ago"
    except Exception:
        return "unknown"


async def safe_edit(bot, chat_id, message_id, text, reply_markup=None) -> None:
    try:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=message_id, text=text,
            reply_markup=reply_markup,
        )
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            logger.warning("safe_edit: %s", e)
    except Exception as e:
        logger.warning("safe_edit unexpected: %s", e)
