"""
meeff.py — Everything the bot knows about the Meeff API in one place.

Endpoints, the headers the official Android app sends, and the calls that several features
share (liking a user). Every constant here was checked against traffic captured from the
real app (version APP_VERSION); when Meeff changes something, this is the only file to edit.
"""

from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

import aiohttp

BASE_URL = "https://api.meeff.com"

# What the official Android app identifies itself as.
APP_VERSION = "7.3.5"
USER_AGENT = "okhttp/5.5.0"

# ── Endpoints ────────────────────────────────────────────────────────────────

# Older Explore URLs the user may paste into the bot (we only read the location from them).
EXPLORE_URL_PREFIX = f"{BASE_URL}/user/explore/"
EXPLORE_URL = f"{BASE_URL}/explore/v1/swipe"                   # POST: next batch of people
ANSWER_URL = f"{BASE_URL}/user/undoableAnswer/v5"              # POST: like / pass a user
FILTER_URL = f"{BASE_URL}/user/updateFilter/v1"                # POST: save search filters

CHATROOM_URL = f"{BASE_URL}/chatroom/dashboard/v1"             # GET:  first page of chatrooms
MORE_CHATROOMS_URL = f"{BASE_URL}/chatroom/more/v1"            # POST: next page (fromDate)
SEND_MESSAGE_URL = f"{BASE_URL}/chat/send/v2"                  # POST: send a chat message
UNSUBSCRIBE_URL = f"{BASE_URL}/chatroom/unsubscribe/v1"        # POST: leave a chatroom

LOUNGE_URL = f"{BASE_URL}/lounge/dashboard/v1"                 # GET:  people who liked you
OPEN_CHATROOM_URL = f"{BASE_URL}/chatroom/open/v2"             # POST: open a chat (waitingRoomId)

INIT_URL = f"{BASE_URL}/api/init/v2"                           # POST: app start-up ping
LOGIN_URL = f"{BASE_URL}/user/login/v4"                        # POST: log in / refresh token
VIBEMEET_COUNT_URL = f"{BASE_URL}/facetalk/vibemeet/history/count/v1"  # GET: cheap token check

CHECK_EMAIL_URL = f"{BASE_URL}/user/checkEmail/v1"             # POST: is this email taken?
UPLOAD_URL = f"{BASE_URL}/media/v1/upload"                     # POST: get a presigned S3 upload
REGISTER_URL = f"{BASE_URL}/user/register/email/v4"            # POST: create an account
RESEND_VERIFICATION_URL = f"{BASE_URL}/user/resendEmailVerification/v1"  # POST


def tos_url(meeff_user_id: str) -> str:
    return f"{BASE_URL}/tos/info/v1/{meeff_user_id}"


def pending_device_url(pending_device_id: str) -> str:
    return f"{BASE_URL}/user/pendingdevice/{pending_device_id}/verify/v1"


# ── Headers ──────────────────────────────────────────────────────────────────

def headers(token: str | None = None, *, json_body: bool = True) -> dict:
    """Headers the app sends. Pass the access token for logged-in calls; use
    json_body=False for GET requests, which carry no body."""
    h = {
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "gzip",
        "accept-language": "en-US",
    }
    if token:
        h["meeff-access-token"] = token
    if json_body:
        h["content-type"] = "application/json; charset=utf-8"
    return h


# ── Shared calls ─────────────────────────────────────────────────────────────

async def like(session: aiohttp.ClientSession, request_headers: dict,
               target_id: str) -> tuple[int, dict]:
    """Like one user. Returns (http_status, parsed_json_body).

    Raises aiohttp.ClientError / asyncio.TimeoutError / ValueError on network or parse errors.
    """
    payload = {
        "userId": target_id,
        "isOkay": True,
        "platform": "android",
        "isSpecialLike": False,
        "locale": "en",
    }
    async with session.post(ANSWER_URL, json=payload, headers=request_headers) as resp:
        return resp.status, await resp.json(content_type=None)


# ── Explore ──────────────────────────────────────────────────────────────────

# A location the bot explores from: (latitude, longitude, is_custom_location).
Location = tuple[float, float, bool]

_LAT_KEYS = ("lat", "latitude")
_LNG_KEYS = ("lng", "lon", "long", "longitude")


def location_from_url(url: str) -> tuple[float, float] | None:
    """Read (lat, lng) from the query string of an Explore URL, if it has them."""
    try:
        query = parse_qs(urlparse(url).query)

        def first(keys):
            for key in keys:
                if query.get(key):
                    return float(query[key][0])
            return None

        lat, lng = first(_LAT_KEYS), first(_LNG_KEYS)
    except ValueError:
        return None
    if lat is None or lng is None or not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return None
    return lat, lng


@dataclass
class ExploreResult:
    status: int
    users: list
    error_code: str = ""


async def explore(session: aiohttp.ClientSession, token: str, location: Location,
                  last_swiped_ids=()) -> ExploreResult:
    """Fetch the next batch of people. `last_swiped_ids` are the users from the previous
    batch, which the app reports so the server doesn't send them again.

    Raises aiohttp.ClientError / asyncio.TimeoutError on network errors.
    """
    lat, lng, custom = location
    payload = {
        "lat": lat,
        "lng": lng,
        "useCustomLocation": custom,
        "lastSwipedUserIDs": list(last_swiped_ids),
        "locale": "en",
    }
    async with session.post(EXPLORE_URL, json=payload, headers=headers(token)) as resp:
        status = resp.status
        try:
            body = await resp.json(content_type=None)
        except ValueError:
            body = {}
    if not isinstance(body, dict):
        body = {}
    # Success: {"success": true, "data": {"users": [...]}, "error": null}
    users = (body.get("data") or {}).get("users") or []
    error = body.get("errorCode") or body.get("error") or ""
    if isinstance(error, dict):
        error = error.get("code") or error.get("errorCode") or ""
    return ExploreResult(status, users, str(error))
