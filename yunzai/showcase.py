"""Select and fetch public role showcases from the pinned Miao services."""

from __future__ import annotations

import json
import math
import os
import re
from http.client import HTTPException
from subprocess import SubprocessError
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from .gacha_link import DirectOnly
from .media import calculate


PROVIDER_LABELS = {
    "miao": "喵喵Api",
    "mgg": "MiniGG-Api",
    "enka": "Enka.Network",
    "hutao": "Hutao-Enka",
    "homo": "Mihomo",
    "avocado": "avocado.wiki",
    "enkaHSR": "EnkaHSR",
}
ENDPOINTS = {
    "mgg": ("https://profile.microgg.cn/api/uid/", "Miao-Plugin/3.1"),
    "enka": ("https://enka.network/api/uid/", "MaiBot-Yunzai/0.1 (game showcase)"),
    "hutao": ("https://enka-api.hut.ao/", "Snap Hutao/miao"),
    "homo": ("https://api.mihomo.me/sr_info/", ""),
    "avocado": ("https://avocado.wiki/v1/raw/info/", "Miao-Plugin/3.1"),
    "enkaHSR": ("https://enka.network/api/hsr/uid/", "Miao-Plugin/3.1"),
}
MANUAL = {
    "gs": {"2": "enka", "3": "mgg", "4": "hutao"},
    "sr": {"2": "homo", "3": "avocado", "4": "enkaHSR"},
}
DEFAULTS = {"gs": ("mgg", "mgg", "enka"), "sr": ("homo", "homo", "homo")}
UID_PARTS = re.compile(r"(18|[1-9])[0-9]{8}")
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MIN_COOLDOWN_SECONDS = 180


class ShowcaseError(ValueError):
    """A failure whose text is suitable for displaying to the requesting user."""


def miao_credentials() -> tuple[str, str] | None:
    """Read the configured operator credentials if they can be used on Miao TLS."""
    qq = os.getenv("YUNZAI_MIAO_API_QQ", "")
    token = os.getenv("YUNZAI_MIAO_API_TOKEN", "")
    if (
        re.fullmatch(r"[0-9]{5,12}", qq)
        and re.fullmatch(r"[A-Za-z0-9_-]{32}", token)
        and not token.startswith("test")
    ):
        return qq, token
    return None


def provider_for(game: str, uid: str, selection: str = "0") -> str:
    """Resolve one service using the UID's official, Bilibili or overseas prefix."""
    if game not in DEFAULTS:
        raise ShowcaseError("当前展柜支持原神和星铁")
    match = UID_PARTS.fullmatch(uid)
    if not match:
        raise ShowcaseError("该UID不属于已支持的展柜分区")
    prefix = int(match[1])
    region = 0 if prefix <= 4 else 1 if prefix == 5 else 2
    choices = str(selection or "0")
    choice = choices[region] if region < len(choices) else choices[0]
    if choice in {"0", "1"} and miao_credentials():
        return "miao"
    return MANUAL[game].get(choice, DEFAULTS[game][region])


def _request(provider: str, game: str, uid: str) -> Request:
    if provider == "miao":
        credentials = miao_credentials()
        if credentials is None:
            raise ShowcaseError("喵喵Api授权未配置")
        qq, token = credentials
        query = urlencode(
            {"uid": uid, "qq": qq, "token": token, "version": 2, "game": game}
        )
        return Request(
            "https://miao.games/profile/data?" + query,
            headers={"Accept": "application/json"},
        )
    directory, user_agent = ENDPOINTS[provider]
    headers = {"Accept": "application/json"}
    if user_agent:
        headers["User-Agent"] = user_agent
    return Request(directory + uid, headers=headers)


def _request_payload(provider: str, game: str, uid: str) -> dict[str, Any]:
    request = _request(provider, game, uid)
    label = PROVIDER_LABELS[provider]
    try:
        # No proxy of ambient origin and no 3xx follow-up for requests carrying a token.
        opener = build_opener(ProxyHandler({}), DirectOnly())
        with opener.open(request, timeout=20) as response:
            data = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        error.close()
        raise ShowcaseError(f"{label} 暂时无法返回展柜数据") from None
    except (OSError, HTTPException, ValueError):
        raise ShowcaseError(f"{label} 展柜请求失败，请稍后重试") from None
    if len(data) > MAX_RESPONSE_BYTES:
        raise ShowcaseError(f"{label} 返回的展柜数据过大")
    try:
        payload = json.loads(data)
    except (ValueError, RecursionError):
        raise ShowcaseError(f"{label} 返回的展柜数据格式异常") from None
    if not isinstance(payload, dict):
        raise ShowcaseError(f"{label} 返回的展柜数据格式异常")
    return payload


def fetch_profile(
    game: str, uid: str, selection: str = "0"
) -> tuple[dict[str, Any], int]:
    """Fetch and normalize the provided UID once, returning avatars and cooldown."""
    avatars, ttl, _ = fetch_showcase(game, uid, selection)
    return avatars, ttl


def fetch_showcase(
    game: str, uid: str, selection: str = "0"
) -> tuple[dict[str, Any], int, dict[str, Any]]:
    """Return public builds, their cooldown and the normalized player header."""
    provider = provider_for(game, uid, selection)
    if int(uid) < 100000006:
        raise ShowcaseError("预设面板无需从公开展柜刷新")
    label = PROVIDER_LABELS[provider]
    payload = _request_payload(provider, game, uid)
    try:
        result = calculate(
            "normalizeShowcase", provider=provider, game=game, uid=uid, payload=payload
        )
    except (
        OSError,
        ValueError,
        TypeError,
        LookupError,
        RecursionError,
        SubprocessError,
    ):
        raise ShowcaseError(f"{label} 展柜数据处理失败") from None
    if not isinstance(result, dict):
        raise ShowcaseError(f"{label} 返回的展柜数据格式异常")
    if result.get("error") and result["error"] != "empty":
        raise ShowcaseError(f"{label} 暂时无法返回展柜数据")
    avatars = result.get("avatars")
    if result.get("error") == "empty" or avatars == {}:
        raise ShowcaseError("展柜没有可用的角色，请在游戏中开启展示角色详情")
    ttl = result.get("ttl")
    if not isinstance(avatars, dict) or type(ttl) not in {int, float}:
        raise ShowcaseError(f"{label} 返回的展柜数据格式异常")
    if type(ttl) is float and not math.isfinite(ttl):
        raise ShowcaseError(f"{label} 返回的展柜数据格式异常")
    header = result.get("header", {})
    if not isinstance(header, dict):
        raise ShowcaseError(f"{label} 返回的展柜数据格式异常")
    return avatars, max(MIN_COOLDOWN_SECONDS, int(ttl)), header
