import logging
import time
from urllib.parse import urlsplit

import aiohttp
from aiogram import types

from bot import ui
from bot.core import meeff, net
from bot.core.db import (
    add_proxy, delete_proxy, get_active_proxy, list_proxies, set_active_proxy,
)

logger = logging.getLogger(__name__)

SCHEMES = ("http", "socks4", "socks5")
IP_ECHO_URL = "https://api.ipify.org"
TEST_TIMEOUT = aiohttp.ClientTimeout(total=15)

EXAMPLES = (
    "<code>socks5://host:1080</code>\n"
    "<code>socks5://user:pass@host:1080</code>\n"
    "<code>http://user:pass@host:8080</code>"
)


def parse_proxy_url(text: str) -> str:
    text = (text or "").strip()
    parts = urlsplit(text)
    if parts.scheme.lower() not in SCHEMES:
        raise ValueError(f"Unsupported or missing scheme. Use one of: {', '.join(SCHEMES)}.")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("The proxy address must not contain a path.")
    try:
        port = parts.port
    except ValueError:
        port = None
    if not parts.hostname or not port:
        raise ValueError("The proxy needs a host and a port.")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    auth = ""
    if parts.username is not None:
        auth = parts.username + (f":{parts.password}" if parts.password is not None else "") + "@"
    return f"{parts.scheme.lower()}://{auth}{host}:{port}"


def describe(url: str) -> str:
    parts = urlsplit(url)
    host = f"[{parts.hostname}]" if ":" in (parts.hostname or "") else parts.hostname
    who = f" ({parts.username})" if parts.username else ""
    return f"{parts.scheme} {host}:{parts.port}{who}"


def _status_text(proxies: list[dict], note: str = "") -> str:
    active = next((p for p in proxies if p["active"]), None)
    rows = [ui.kv("Route", describe(active["url"]) if active else "Direct (no proxy)")]
    if proxies:
        rows.append(ui.kv(f"Saved ({len(proxies)})", ""))
        rows += [f"{i}. {'✅ ' if p['active'] else ''}{ui.esc(describe(p['url']))}" for i, p in enumerate(proxies, 1)]
    else:
        rows.append(ui.kv("Saved", "none"))
    rows += [
        "",
        f"Add: {ui.cmd('proxy add', 'url')}",
        f"Use: {ui.cmd('proxy use', 'n')} · Remove: {ui.cmd('proxy remove', 'n')}",
        "Direct: <code>/proxy off</code> · Test: <code>/proxy test</code>",
    ]
    panel = ui.status_panel("Proxy", rows, "Running jobs finish on their previous route.", enabled=active is not None)
    return f"{note}\n\n{panel}" if note else panel


def _markup(proxies: list[dict]):
    rows = []
    for i, p in enumerate(proxies, 1):
        label = f"{'✅ ' if p['active'] else ''}{i}. {describe(p['url'])}"
        rows.append([ui.button(label, f"proxy_use:{p['id']}"), ui.button("Delete", f"proxy_del:{p['id']}")])
    rows.append([ui.button("Direct", "proxy_off"), ui.button("Test", "proxy_test")])
    rows.append([ui.button(ui.BTN_BACK, "back_to_menu")])
    return ui.keyboard(*rows)


async def apply_saved_proxy() -> None:
    net.set_proxy(await get_active_proxy())


async def _probe() -> str:
    started = time.perf_counter()
    try:
        async with net.new_session(limit=2) as session:
            async with session.get(meeff.BASE_URL, timeout=TEST_TIMEOUT) as resp:
                status = resp.status
            elapsed = int((time.perf_counter() - started) * 1000)
            try:
                async with session.get(IP_ECHO_URL, timeout=TEST_TIMEOUT) as resp:
                    ip = (await resp.text()).strip()[:64]
            except Exception:
                ip = "unknown"
    except Exception as exc:
        return ui.failure("Test failed", f"{ui.esc(type(exc).__name__)}: {ui.esc(str(exc)[:200])}")
    return ui.success(
        "Reachable",
        f"{ui.kv('Meeff response', f'HTTP {status} in {elapsed} ms')}\n{ui.kv('Exit IP', ip, code=True)}",
    )


async def _show(message, note: str = "", edit: bool = False) -> None:
    proxies = await list_proxies()
    text, markup = _status_text(proxies, note), _markup(proxies)
    if edit:
        await ui.safe_edit(message.bot, message.chat.id, message.message_id, text, markup)
    else:
        await message.answer(text, reply_markup=markup)


def _result_note(ok: bool, text: str) -> str:
    return ui.success(text) if ok else ui.warning(text)


async def _activate(proxy_id: int | None, proxies: list[dict]) -> tuple[bool, str]:
    if proxy_id is not None and not any(p["id"] == proxy_id for p in proxies):
        return False, "That proxy no longer exists."
    if not await set_active_proxy(proxy_id):
        return False, "That proxy no longer exists."
    try:
        net.set_proxy(await get_active_proxy())
    except net.ProxyUnavailableError as exc:
        await set_active_proxy(None)
        net.set_proxy(None)
        return False, str(exc)
    return True, "Using a direct connection." if proxy_id is None else "Proxy activated."


async def proxy_command_handler(message: types.Message) -> None:
    args = (message.text or "").split()[1:]
    action = args[0].lower() if args else ""
    proxies = await list_proxies()

    if action == "add":
        if len(args) < 2:
            await message.reply(f"{ui.usage('proxy add', 'url')}\n\n{EXAMPLES}")
            return
        try:
            url = parse_proxy_url(args[1])
        except ValueError as exc:
            await message.reply(ui.warning("Invalid proxy", f"{ui.esc(exc)}\n\n{EXAMPLES}"))
            return
        try:
            await message.delete()
        except Exception:
            pass
        new_id = await add_proxy(url)
        note = ui.success("Proxy added", "Tap it below to use it.") if new_id else ui.info("Already saved")
        await _show(message, note)
        return

    if action in ("use", "remove", "delete", "rm"):
        try:
            target = proxies[int(args[1]) - 1]
        except (IndexError, ValueError):
            await message.reply(f"{ui.usage(f'proxy {action}', 'n')}\n{ui.hint('Numbers are shown in /proxy.')}")
            return
        if action == "use":
            note = _result_note(*await _activate(target["id"], proxies))
        else:
            await delete_proxy(target["id"])
            if target["active"]:
                net.set_proxy(None)
                note = ui.success("Proxy removed", "Now using a direct connection.")
            else:
                note = ui.success("Proxy removed")
        await _show(message, note)
        return

    if action == "off":
        await _show(message, _result_note(*await _activate(None, proxies)))
        return

    if action == "test":
        wait = await message.answer(ui.working("Testing connection"))
        result = await _probe()
        await ui.safe_edit(message.bot, message.chat.id, wait.message_id, result)
        return

    await _show(message)


async def handle_proxy_callback(callback_query: types.CallbackQuery, is_admin: bool) -> bool:
    data = callback_query.data or ""
    if not (data == "proxy_open" or data.startswith("proxy_")):
        return False
    if not is_admin:
        await callback_query.answer(ui.ADMINS_ONLY, show_alert=True)
        return True

    message = callback_query.message
    proxies = await list_proxies()

    if data == "proxy_open":
        await callback_query.answer()
        await _show(message, edit=True)
        return True

    if data == "proxy_test":
        await callback_query.answer("Testing…")
        result = await _probe()
        await _show(message, result, edit=True)
        return True

    if data == "proxy_off":
        _, note = await _activate(None, proxies)
        await callback_query.answer(note)
        await _show(message, edit=True)
        return True

    prefix, _, raw = data.partition(":")
    try:
        proxy_id = int(raw)
    except ValueError:
        await callback_query.answer("Invalid request.")
        return True

    target = next((p for p in proxies if p["id"] == proxy_id), None)
    if prefix == "proxy_use":
        if target and target["active"]:
            await callback_query.answer("Already active.")
            return True
        await callback_query.answer((await _activate(proxy_id, proxies))[1])
    elif prefix == "proxy_del":
        if target is None:
            await callback_query.answer("That proxy no longer exists.")
        else:
            await delete_proxy(proxy_id)
            if target["active"]:
                net.set_proxy(None)
                await callback_query.answer("Proxy removed. Using a direct connection.")
            else:
                await callback_query.answer("Proxy removed.")
    else:
        await callback_query.answer()
        return True
    await _show(message, edit=True)
    return True
