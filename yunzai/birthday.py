"""原神留影叙佳期，凭据来自当前 QQ 用户绑定的原神账号。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from http.cookies import SimpleCookie
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from .calendar import official_image, read_public
from .gacha_link import DirectOnly
from .gallery import identify
from .hoyo import Vault

PATTERN = r"(?:留影(?:叙佳期)?|领?(?:角色)?生日卡?)"
ACTIVITY = "20220301153521"


def request(url: str, cookie: str, payload: dict | None = None) -> tuple[dict, str]:
    headers = {
        "Cookie": cookie,
        "Referer": "https://webstatic.mihoyo.com/",
        "Origin": "https://webstatic.mihoyo.com",
        "Content-Type": "application/json;charset=UTF-8",
    }
    body = json.dumps(payload).encode() if payload is not None else None
    try:
        with build_opener(DirectOnly()).open(
            Request(url, body, headers), timeout=12
        ) as response:
            packet = json.loads(response.read(256 * 1024))
            badge = ""
            for line in response.headers.get_all("Set-Cookie", []):
                cookies = SimpleCookie()
                cookies.load(line)
                if "e_hk4e_token" in cookies:
                    badge = cookies["e_hk4e_token"].value
    except Exception:
        raise ValueError("留影服务暂时无法访问，请稍后再试") from None
    if packet.get("retcode") != 0:
        raise ValueError("留影服务未确认本次请求，请检查活动状态或刷新绑定后再试")
    return packet.get("data") or {}, badge


async def collect(vault: Vault, owner: str, uid: str) -> AsyncIterator[str | bytes]:
    try:
        region, cookie = vault.credential(owner, "gs", uid)
    except ValueError:
        yield "请先绑定CK再使用本功能哦~"
        return
    server = {
        "5": "cn_qd01",
        "6": "os_usa",
        "7": "os_euro",
        "8": "os_asia",
        "18": "os_asia",
        "9": "os_cht",
    }.get(uid[:-8], "cn_gf01")
    biz = "hk4e_global" if region == "os" else "hk4e_cn"
    domain = "api-os-takumi.mihoyo.com" if region == "os" else "api-takumi.mihoyo.com"
    try:
        _, token = await asyncio.to_thread(
            request,
            f"https://{domain}/common/badge/v1/login/account",
            cookie,
            {"uid": int(uid), "game_biz": biz, "lang": "zh-cn", "region": server},
        )
        if not token:
            raise ValueError("获取留影活动授权失败，请刷新绑定后再试")
        activity = "https://hk4e-api.mihoyo.com/event/birthdaystar/account/"
        query = "?" + urlencode(
            dict(
                lang="zh-cn",
                badge_uid=uid,
                badge_region=server,
                game_biz=biz,
                activity_id=ACTIVITY,
            )
        )
        headers = "e_hk4e_token=" + token + ";" + cookie
        data, _ = await asyncio.to_thread(request, activity + "index" + query, headers)
        roles = data.get("role")
        if not isinstance(roles, list):
            raise ValueError("获取生日角色失败，请稍后再试")
        if not roles:
            yield "今天没有生日角色哦~"
        for role in roles:
            name = str(role["name"])[:40]
            role_id = int(role["role_id"])
            url = role.get("take_picture")
            if not official_image(url):
                raise ValueError("生日卡图片暂不可用")
            yield f"正在获取{name}的图片，请稍等~"
            raw = await asyncio.to_thread(read_public, url, 16 * 1024 * 1024)
            identify(raw)
            yield raw
            await asyncio.to_thread(
                request,
                activity + "post_my_draw" + query,
                headers,
                {"role_id": role_id},
            )
            yield f"获取{name}的图片成功~"
    except ValueError as error:
        yield (
            str(error)
            if str(error).startswith(("留影", "生日卡", "获取"))
            else "获取生日角色失败，请稍后再试"
        )
    except (OSError, KeyError, TypeError):
        yield "获取角色留影叙佳期图片失败，请稍后再试"
