
from dataclasses import dataclass

from bot import ui


@dataclass(frozen=True)
class Flow:
    prefix: str
    running: str
    result: str
    confirm_action: str
    cancelled_name: str
    pending_key: str | None = None


async def handle_scope_callback(flow: Flow, callback_query, state, bot, user_id,
                                get_current_account, get_tokens, run_fn) -> bool:
    data = callback_query.data
    if not data.startswith(flow.prefix + "_"):
        return False
    action = data[len(flow.prefix) + 1:]
    if action not in ("current", "all", "confirm", "cancel"):
        return False

    def pop_pending() -> None:
        if flow.pending_key:
            state.pop(flow.pending_key, None)

    async def run(token: str, name: str, status_message) -> int:
        args = [token]
        if flow.pending_key:
            args.append(state.get(flow.pending_key, []))
        return await run_fn(
            *args, status_message=status_message, bot=bot, chat_id=user_id, label=name
        ) or 0

    if action == "current":
        await callback_query.answer(ui.PROCESSING)
        token = await get_current_account(user_id)
        tokens = await get_tokens(user_id)
        name = next((t["name"] for t in tokens if t["token"] == token), "Unknown")
        status_message = await callback_query.message.edit_text(
            ui.account_status(name, flow.running), parse_mode="HTML"
        )
        count = await run(token, name, status_message)
        await status_message.edit_text(
            ui.account_status(name, f"{flow.result}: {count}"), parse_mode="HTML"
        )
        pop_pending()

    elif action == "all":
        await callback_query.answer()
        tokens = await get_tokens(user_id)
        await callback_query.message.edit_text(
            ui.confirm_all_text(flow.confirm_action, [t["name"] for t in tokens]),
            reply_markup=ui.confirm_markup(flow.prefix),
            parse_mode="HTML",
        )

    elif action == "confirm":
        await callback_query.answer(ui.PROCESSING)
        status_message = await callback_query.message.edit_text(flow.running)
        tokens = await get_tokens(user_id)
        if not tokens:
            await status_message.edit_text(ui.NO_ACCOUNTS)
            return True
        counts = []
        for idx, token_info in enumerate(tokens):
            name = token_info.get("name", f"Account {idx + 1}")
            await status_message.edit_text(
                ui.account_status(name, flow.running), parse_mode="HTML"
            )
            count = await run(token_info["token"], name, status_message)
            counts.append(count)
            await status_message.edit_text(
                ui.account_status(name, f"{flow.result}: {count}"), parse_mode="HTML"
            )
        await status_message.edit_text(
            ui.multi_summary(len(tokens), f"{flow.result}: {sum(counts)}", counts),
            parse_mode="HTML",
        )
        pop_pending()

    else:
        await callback_query.answer(ui.CANCELLED)
        pop_pending()
        await callback_query.message.edit_text(ui.cancelled(flow.cancelled_name))

    return True
