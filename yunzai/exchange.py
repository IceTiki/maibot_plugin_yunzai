"""Public livestream redemption codes from the game's official announcement."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener, urlopen

from .gacha_link import DirectOnly
from .hoyo import Vault, games, is_overseas_uid
from .transport import ForwardText

PATTERN = r"(?:原神|星铁|崩铁|崩三|崩坏三|崩坏3|绝区零)?(?:直播|前瞻)?兑换码"
REDEEM = r"(?:兑换码使用|cdk-u)(.+)"
REDEEM_ROUTES = {
    "gs": ("sg-hk4e-api.hoyolab.com", "hk4e_global"),
    "sr": ("sg-hkrpg-api.hoyolab.com", "hkrpg_global"),
    "zzz": ("public-operation-nap.hoyolab.com", "nap_global"),
}
ACCOUNTS = {
    "gs": (2, "75276539"),
    "sr": (6, "80823548"),
    "hi3": (1, "73565430"),
    "zzz": (8, "152039148"),
}
ZONE = timezone(timedelta(hours=8))
ACT = re.compile(r'[?&]act_id=([A-Za-z0-9]+)(?=$|[&#"\\\s])')
LIVE_URL = re.compile(
    r'https://webstatic\.mihoyo\.com/bbs/event/live/index\.html\?[^"\\\s<>]+'
)
POST_DAYS = {"gs": 5, "sr": 1, "hi3": 5, "zzz": 1}
NAV_DAYS = {"gs": 3, "sr": 1, "hi3": 1, "zzz": 2}


def get(url: str, activity: str = "") -> dict:
    headers = {"User-Agent": "MaiBot-Yunzai/0.1"}
    if activity:
        headers["x-rpc-act_id"] = activity
    with urlopen(Request(url, headers=headers), timeout=10) as resp:
        packet = json.loads(resp.read(4 * 1024 * 1024))
    if isinstance(packet, dict) and packet.get("retcode") == 0:
        data = packet.get("data")
        if isinstance(data, dict):
            return data
    return {}


def _load(url: str, activity: str = "") -> dict:
    try:
        data = get(url, activity) if activity else get(url)
    except (OSError, HTTPException, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _rows(data: dict, key: str) -> list[dict]:
    rows = data.get(key)
    return (
        [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    )


def _date(timestamp: object) -> datetime | None:
    if type(timestamp) not in (int, float, str):
        return None
    try:
        seconds = int(timestamp)
        return datetime.fromtimestamp(seconds, ZONE) if seconds > 0 else None
    except (ValueError, OverflowError, OSError):
        return None


def _post_activity(author: str) -> tuple[str, datetime | None]:
    posts = _load(
        "https://bbs-api.mihoyo.com/painter/api/user_instant/list?"
        + urlencode({"offset": 0, "size": 20, "uid": author})
    )
    for row in _rows(posts, "list"):
        wrapper = row.get("post")
        post = wrapper.get("post") if isinstance(wrapper, dict) else None
        if not isinstance(post, dict):
            continue
        published = _date(post.get("created_at"))
        content = post.get("structured_content")
        if published is None or not isinstance(content, str):
            continue
        for url in LIVE_URL.findall(content.replace("\\/", "/")):
            if match := ACT.search(url):
                return match[1], published
    return "", None


def _navigation_activity(gid: int) -> str:
    nav = _load(
        f"https://bbs-api.miyoushe.com/apihub/api/home/new?gids={gid}&parts=1%2C3%2C4"
    )
    for item in _rows(nav, "navigator"):
        name, path = item.get("name"), item.get("app_path")
        if (
            isinstance(name, str)
            and re.search("前瞻|特别节目", name)
            and isinstance(path, str)
        ):
            if match := ACT.search(path):
                return match[1]
    return ""


def codes(game: str, command: str) -> ForwardText | str:
    """Look up the activity and resolve publication times in the Chinese server timezone."""
    if command.startswith(("崩三", "崩坏三", "崩坏3")):
        game = "hi3"
    if command.startswith("崩铁"):
        game = "sr"
    gid, author = ACCOUNTS[game]
    now = int(time.time())
    activity, published = _post_activity(author)
    if not activity:
        activity = _navigation_activity(gid)
    if not activity:
        return "暂未获取到当期前瞻直播活动"
    live = _load("https://api-takumi.mihoyo.com/event/miyolive/index", activity).get(
        "live"
    )
    if not isinstance(live, dict):
        return "暂未获取到直播兑换码"
    title = live.get("title")
    if not isinstance(title, str) or not title:
        title = "前瞻"
    version = live.get("code_ver")
    try:
        pending = int(live.get("remain", 0)) > 0
    except (TypeError, ValueError, OverflowError):
        pending = True
    if pending or type(version) not in (str, int) or version == "":
        return f"暂无{title}直播兑换码"
    query = urlencode({"version": version, "time": now})
    items = _rows(
        _load(
            "https://api-takumi-static.mihoyo.com/event/miyolive/refreshCode?" + query,
            activity,
        ),
        "code_list",
    )
    available = [
        row["code"]
        for row in items
        if isinstance(row.get("code"), str) and row["code"].strip()
    ]
    if not available:
        return f"暂无{title}直播兑换码"
    start = published
    if start is None:
        start = next(
            (
                date
                for row in items
                if (date := _date(row.get("to_get_time"))) is not None
            ),
            None,
        )
    deadline = "暂未获取"
    if start is not None:
        try:
            date = start + timedelta(days=(POST_DAYS if published else NAV_DAYS)[game])
        except OverflowError:
            pass
        else:
            day = (
                f"{date.year}-{date.month}-{date.day}"
                if published
                else date.strftime("%Y-%m-%d")
            )
            deadline = day + (" 12:00:00" if game == "gs" else " 23:59:59")
    summary = f"{title}-直播兑换码"
    return ForwardText(summary, (summary, "兑换码过期时间: \n" + deadline, *available))


def redeem(vault: Vault, owner: str, game: str, uid: str, code: str) -> str:
    """Submit one code to the selected game's original endpoint and read its receipt."""
    from genshin import utility

    code = code.strip()
    if not code:
        return "请在指令后填写一个兑换码"
    if not is_overseas_uid(game, uid):
        return "兑换码使用只支持国际服uid"
    region, cookie = vault.credential(owner, game, uid)
    if region != "os":
        return "该 UID 的授权区服与国际服不符，请私聊重新绑定国际服 Cookie"
    host, biz = REDEEM_ROUTES[game]
    if game == "sr" and uid[:-8] == "18":
        server = "prod_official_asia"
    else:
        server = utility.recognize_server(int(uid), games()[game])
    query = urlencode(
        {
            "cdkey": code,
            "game_biz": biz,
            "lang": "zh-cn",
            "region": server,
            "t": time.time_ns() // 1_000_000,
            "uid": uid,
        }
    )
    request = Request(
        f"https://{host}/common/apicdkey/api/webExchangeCdkeyHyl?{query}",
        headers={"Cookie": cookie, "User-Agent": "MaiBot-Yunzai/0.1"},
    )
    unconfirmed = "接口未返回兑换结果，请在游戏内确认"
    try:
        with build_opener(DirectOnly()).open(request, timeout=12) as reply:
            packet = json.loads(reply.read(256 * 1024))
    except HTTPError as error:
        if error.code == 429:
            return "兑换请求过于频繁，请稍后再试"
        return unconfirmed
    except (OSError, HTTPException, ValueError):
        return unconfirmed
    if not isinstance(packet, dict):
        return unconfirmed
    raw_code = packet.get("retcode")
    if isinstance(raw_code, str) and re.fullmatch(r"-?[0-9]{1,8}", raw_code):
        raw_code = int(raw_code)
    if type(raw_code) is not int:
        return unconfirmed
    if raw_code != 0:
        reason = packet.get("message")
        reason = reason.strip() if isinstance(reason, str) and reason.strip() else "error"
        if raw_code in {-100, -1, 1001, 10001, 10103} and re.search(
            "登录|login", reason, re.I
        ):
            return f"UID:{uid}，米游社Cookie已失效"
        return f"UID:{uid}，米游社接口报错，暂时无法查询：{reason}"
    data = packet.get("data")
    receipt = data.get("msg") if isinstance(data, dict) else None
    return receipt if isinstance(receipt, str) and receipt.strip() else unconfirmed
