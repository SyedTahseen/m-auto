"""
flow.py — The shared "run on current account / all accounts" callback flow.

Lounge messages, chatroom messages and unsubscribing all follow the same steps:
    <prefix>_current  → run on the active account
    <prefix>_all      → ask for confirmation
    <prefix>_confirm  → run on every account, one after another, then summarise
    <prefix>_cancel   → drop the pending request

Each feature supplies a `Flow` describing its wording and calls `handle_scope_callback`.
"""

from dataclasses import dataclass

import ui


@dataclass(frozen=True)
class Flow:
    prefix: str                  # callback prefix: "lounge" / "chatroom" / "unsubscribe"
    running: str                 # "Sending messages…"
    result: str                  # "Messages sent" → "Messages sent: 3"
    confirm_action: str          # "send the lounge message" → "You chose to <…> for all accounts"
    cancelled_name: str          # "Lounge message" → "Lounge message cancelled."
    pending_key: str | None = None   # state key holding the messages to send (None = no payload)


async def handle_scope_callback(flow: Flow, callback_query, state, bot, user_id,
                                get_current_account, get_tokens, run_fn) -> bool:
    """Handle one of the four callbacks above. Returns True if `callback_query` was ours.

    `run_fn(token, [messages,] status_message=, bot=, chat_id=, label=)` does the work for
    one account and returns a count; the payload argument is passed only if the flow has one.
    """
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

    else:  # cancel
        await callback_query.answer(ui.CANCELLED)
        pop_pending()
        await callback_query.message.edit_text(ui.cancelled(flow.cancelled_name))

    return True
