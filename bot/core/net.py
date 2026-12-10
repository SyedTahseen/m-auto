import asyncio
import contextlib
import logging
from typing import AsyncIterator

import aiohttp

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=45, connect=15)

_session: aiohttp.ClientSession | None = None
_proxy_url: str | None = None


class ProxyUnavailableError(RuntimeError):
    pass


def get_proxy() -> str | None:
    return _proxy_url


def _proxy_connector_class():
    try:
        from aiohttp_socks import ProxyConnector
    except ImportError as exc:
        raise ProxyUnavailableError(
            "Proxy support needs the 'aiohttp-socks' package. Install it with: pip install aiohttp-socks"
        ) from exc
    return ProxyConnector


def _connector(limit: int, **kwargs) -> aiohttp.BaseConnector:
    if _proxy_url:
        return _proxy_connector_class().from_url(_proxy_url, limit=limit, **kwargs)
    return aiohttp.TCPConnector(limit=limit, **kwargs)


def new_session(limit: int = 100, **kwargs) -> aiohttp.ClientSession:
    kwargs.setdefault("timeout", REQUEST_TIMEOUT)
    return aiohttp.ClientSession(connector=_connector(limit), **kwargs)


def get_session() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(
            connector=_connector(50, keepalive_timeout=30),
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=REQUEST_TIMEOUT,
        )
    return _session


@contextlib.asynccontextmanager
async def shared_session() -> AsyncIterator[aiohttp.ClientSession]:
    yield get_session()


async def _close_later(session: aiohttp.ClientSession, delay: float) -> None:
    await asyncio.sleep(delay)
    if not session.closed:
        await session.close()


def set_proxy(url: str | None) -> None:
    global _session, _proxy_url
    if url:
        _proxy_connector_class()
    _proxy_url = url or None
    old, _session = _session, None
    if old is not None and not old.closed:
        asyncio.get_running_loop().create_task(_close_later(old, 60))
    logger.info("Proxy %s", "enabled" if _proxy_url else "disabled (direct)")


async def close_session() -> None:
    global _session
    if _session is not None and not _session.closed:
        await _session.close()
    _session = None
