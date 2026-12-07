import random

from bot.core.meeff import APP_VERSION

ANDROID_DEVICES = [
    {
        "brand": "ONEPLUS",
        "model": "CPH2691",
        "device": "OP5D3BL1",
        "product": "CPH2691IN",
        "display": "CPH2691_16.0.2.400(EX01)",
        "os": "Android v16",
    },
    {
        "brand": "SAMSUNG",
        "model": "SM-S928B",
        "device": "b0q",
        "product": "SM-S928BZKGXFE",
        "display": "S928BXXS3AXL1",
        "os": "Android v14",
    },
    {
        "brand": "XIAOMI",
        "model": "23127PN0CC",
        "device": "aristotle",
        "product": "aristotle_global",
        "display": "23127PN0CC_V816.0.5.0.UMCMIXM",
        "os": "Android v13",
    },
    {
        "brand": "GOOGLE",
        "model": "Pixel 8 Pro",
        "device": "husky",
        "product": "husky",
        "display": "AP2A.240805.005",
        "os": "Android v14",
    },
    {
        "brand": "SAMSUNG",
        "model": "SM-A546E",
        "device": "a54x",
        "product": "SM-A546EZKDINS",
        "display": "A546EXXS5CXL1",
        "os": "Android v14",
    },
    {
        "brand": "GOOGLE",
        "model": "Pixel 7",
        "device": "panther",
        "product": "panther",
        "display": "TQ3A.230901.001",
        "os": "Android v13",
    },
    {
        "brand": "GOOGLE",
        "model": "Pixel 9 Pro",
        "device": "caiman",
        "product": "caiman",
        "display": "AP4A.250205.002",
        "os": "Android v15",
    },
    {
        "brand": "SAMSUNG",
        "model": "SM-S911B",
        "device": "dm1q",
        "product": "dm1qxxx",
        "display": "S911BXXS4CXA1",
        "os": "Android v14",
    },
    {
        "brand": "SAMSUNG",
        "model": "SM-A346E",
        "device": "a34x",
        "product": "a34xins",
        "display": "A346EXXS5CXK1",
        "os": "Android v14",
    },
    {
        "brand": "XIAOMI",
        "model": "23021RAAEG",
        "device": "tapas",
        "product": "tapas_global",
        "display": "TKQ1.221114.001",
        "os": "Android v13",
    },
    {
        "brand": "ONEPLUS",
        "model": "CPH2449",
        "device": "OP594DL1",
        "product": "CPH2449",
        "display": "CPH2449_14.0.0.610(EX01)",
        "os": "Android v14",
    },
    {
        "brand": "MOTOROLA",
        "model": "XT2303-2",
        "device": "lyriq",
        "product": "lyriq_g",
        "display": "T1TLS33.73-26-3-6",
        "os": "Android v13",
    },
]

REGION_OFFSETS = {
    "US": ["-0500", "-0600", "-0700", "-0800"],
    "KR": ["+0900"],
    "RU": ["+0300"],
    "BR": ["-0300"],
    "IN": ["+0530"],
    "GB": ["+0000", "+0100"],
    "DE": ["+0100", "+0200"],
    "PK": ["+0500"],
    "AU": ["+1000", "+1100"],
    "CA": ["-0500", "-0700"],
}

_TOKEN_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_PUSH_TOKEN_TAIL = 113


def random_hex(length=16):
    return "".join(random.choices("0123456789abcdef", k=length))


def random_push_token():
    instance = "".join(random.choices(_TOKEN_CHARS, k=22))
    tail = "".join(random.choices(_TOKEN_CHARS, k=_PUSH_TOKEN_TAIL))
    return f"{instance}:APA91b{tail}"


def random_device_info():
    d = random.choice(ANDROID_DEVICES)
    region = random.choice(list(REGION_OFFSETS))
    gmt_offset = random.choice(REGION_OFFSETS[region])
    device_unique_id = random_hex(16)
    push_token = random_push_token()
    return {
        "os": d["os"],
        "platform": "android",
        "device": f"BRAND: {d['brand']}, MODEL: {d['model']}, DEVICE: {d['device']}, PRODUCT: {d['product']}, DISPLAY: {d['display']}",
        "pushToken": push_token,
        "deviceUniqueId": device_unique_id,
        "deviceLanguage": "en",
        "deviceRegion": region,
        "simRegion": "",
        "deviceGmtOffset": gmt_offset,
        "deviceRooted": 0,
        "deviceEmulator": 0,
        "appVersion": APP_VERSION,
    }
