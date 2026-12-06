
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

import aiohttp

BASE_URL = "https://api.meeff.com"

APP_VERSION = "7.3.5"
USER_AGENT = "okhttp/5.5.0"


EXPLORE_URL_PREFIX = f"{BASE_URL}/user/explore/"
EXPLORE_URL = f"{BASE_URL}/explore/v1/swipe"
ANSWER_URL = f"{BASE_URL}/user/undoableAnswer/v5"
FILTER_URL = f"{BASE_URL}/user/updateFilter/v1"

CHATROOM_URL = f"{BASE_URL}/chatroom/dashboard/v1"
MORE_CHATROOMS_URL = f"{BASE_URL}/chatroom/more/v1"
SEND_MESSAGE_URL = f"{BASE_URL}/chat/send/v2"
UNSUBSCRIBE_URL = f"{BASE_URL}/chatroom/unsubscribe/v1"

LOUNGE_URL = f"{BASE_URL}/lounge/dashboard/v1"
OPEN_CHATROOM_URL = f"{BASE_URL}/chatroom/open/v2"

INIT_URL = f"{BASE_URL}/api/init/v2"
LOGIN_URL = f"{BASE_URL}/user/login/v4"
VIBEMEET_COUNT_URL = f"{BASE_URL}/facetalk/vibemeet/history/count/v1"

CHECK_EMAIL_URL = f"{BASE_URL}/user/checkEmail/v1"
UPLOAD_URL = f"{BASE_URL}/media/v1/upload"
REGISTER_URL = f"{BASE_URL}/user/register/email/v4"
RESEND_VERIFICATION_URL = f"{BASE_URL}/user/resendEmailVerification/v1"


def tos_url(meeff_user_id: str) -> str:
    return f"{BASE_URL}/tos/info/v1/{meeff_user_id}"


def pending_device_url(pending_device_id: str) -> str:
    return f"{BASE_URL}/user/pendingdevice/{pending_device_id}/verify/v1"


def headers(token: str | None = None, *, json_body: bool = True) -> dict:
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


async def like(session: aiohttp.ClientSession, request_headers: dict,
               target_id: str) -> tuple[int, dict]:
    payload = {
        "userId": target_id,
        "isOkay": True,
        "platform": "android",
        "isSpecialLike": False,
        "locale": "en",
    }
    async with session.post(ANSWER_URL, json=payload, headers=request_headers) as resp:
        return resp.status, await resp.json(content_type=None)


Location = tuple[float, float, bool]

_LAT_KEYS = ("lat", "latitude")
_LNG_KEYS = ("lng", "lon", "long", "longitude")


def location_from_url(url: str) -> tuple[float, float] | None:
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
    users = (body.get("data") or {}).get("users") or []
    error = body.get("errorCode") or body.get("error") or ""
    if isinstance(error, dict):
        error = error.get("code") or error.get("errorCode") or ""
    return ExploreResult(status, users, str(error))
