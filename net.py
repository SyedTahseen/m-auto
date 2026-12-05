"""
net.py — One shared aiohttp session for short, one-off API calls.

Opening a new ClientSession per call means a fresh TCP + TLS handshake every time
(often a few hundred ms), which is felt as command lag. Calls that only make a request
or two use `shared_session()` instead, so connections are kept alive and reused.

Long-running loops (likes, lounge, chatroom, ...) still own their own session.

The session uses a DummyCookieJar, exactly like a brand-new per-call session would
have behaved: cookies are never shared between requests or between accounts.
"""

import contextlib
from typing import AsyncIterator

import aiohttp

# Headers every Meeff API call needs (the access token is added per request).
API_HEADERS = {
    "User-Agent": "okhttp/4.12.0",
    "Accept-Encoding": "gzip",
    "content-type": "application/json; charset=utf-8",
}

_session: aiohttp.ClientSession | None = None


def get_session() -> aiohttp.ClientSession:
    """Return the shared session, creating it on first use (must be called inside the event loop)."""
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(limit=50, keepalive_timeout=30),
            cookie_jar=aiohttp.DummyCookieJar(),
        )
    return _session


@contextlib.asynccontextmanager
async def shared_session() -> AsyncIterator[aiohttp.ClientSession]:
    """Drop-in replacement for `aiohttp.ClientSession()` that does NOT close on exit."""
    yield get_session()


async def close_session() -> None:
    """Close the shared session (call once on shutdown)."""
    global _session
    if _session is not None and not _session.closed:
        await _session.close()
    _session = None
