"""Character strategy images from the seven upstream HoYoLAB collections."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from .calendar import official_image, read_public, replace
from .character_card import INDEX, resolve_for_account
from .gallery import identify
from .news import api
from .store import Store
from .transport import Target

PATTERN = r"(?:(?:更新)?[^#\s]{1,32}攻略[1-7]?|攻略(?:说明|帮助)?|设置默认攻略[1-7]?)"
SOURCES = [
    "西风驿站",
    "原神观测枢",
    "派蒙喵喵屋",
    "OH是姜姜呀",
    "曉K",
    "坤易",
    "婧枫赛赛",
]
COLLECTIONS = [
    [2319292, 2319293, 2319295, 2319296, 2319299, 2319294, 2319298, 642956],
    [813033],
    [341284],
    [341523],
    [1582613],
    [22148],
    [1812949],
]
OSS = "?x-oss-process=image//resize,s_1200/quality,q_90/auto-orient,0/interlace,1/format,jpg"
HELP = (
    "攻略帮助:\n#心海攻略[1234567]\n#更新早柚攻略[1234567]\n#设置默认攻略[1234567]"
    "\n示例: 心海攻略4\n\n攻略来源:\n"
    + "\n".join(f"{i}——{name}" for i, name in enumerate(SOURCES, 1))
    + "(角色配队一图流)"
)
HELP_COMMANDS = {"攻略", "攻略帮助", "攻略说明"}
SETTING = re.compile(r"设置默认攻略([1-7])?")
GUIDE = re.compile(r"(更新)?([^#\s]{1,32})攻略([1-7])?")
TRAVELERS = ("风主", "岩主", "雷主", "草主", "水主")
TRAVELER_IDS = {"10000005", "10000007", "20000000"}
SETTING_HELP = "默认攻略设置方式为: \n#设置默认攻略[1234567] \n 请增加数字1-7其中一个"


def select_image(name: str, group: int, posts: list) -> str:
    for item in posts:
        post = item.get("post") or {}
        images = item.get("image_list") or []
        if group == 4:
            content = post.get("structured_content") or ""
            content = content.replace(r"\/{}", "").replace(r"\"", '"')
            match = re.search(
                re.escape(name) + r'】.*?"image"\s*:\s*"([^"]+)"', content, re.S
            )
            if match:
                url = next(
                    (
                        img.get("url", "")
                        for img in images
                        if str(img.get("image_id")) == match[1]
                    ),
                    "",
                )
                if url:
                    return url
        elif name in post.get("subject", "") and images:
            return max(reversed(images), key=lambda img: int(img.get("size") or 0)).get(
                "url", ""
            )
    return ""


def guide_role(store: Store, target: Target, name: str) -> tuple[str, bool] | None:
    """Resolve an original guide name and flag a traveler needing an element."""
    name = re.sub(r"老婆|老公|(?:18|[1-9])[0-9]{8}", "", name).strip()
    if name in TRAVELERS:
        return name, False
    role = resolve_for_account(store, target.account, name, "gs")
    if role is None or role[0] != "gs":
        return None
    if role[1] in TRAVELER_IDS:
        mapped = store.alias("account:" + target.account, "gs", name)
        if mapped in TRAVELERS:
            return mapped, False
        return INDEX["gs"]["chars"][role[1]]["name"], True
    return INDEX["gs"]["chars"][role[1]]["name"], False


def accepts(store: Store, target: Target, cmd: str) -> bool:
    """Check a normalized QQ guide command without fetching or reading images."""
    if cmd in HELP_COMMANDS or SETTING.fullmatch(cmd):
        return True
    match = GUIDE.fullmatch(cmd)
    return match is not None and guide_role(store, target, match[2]) is not None


async def command(store: Store, target: Target, cmd: str) -> bytes | str | None:
    if cmd in HELP_COMMANDS:
        return HELP
    setting = SETTING.fullmatch(cmd)
    match = GUIDE.fullmatch(cmd) if setting is None else None
    if setting is not None and not setting[1]:
        return SETTING_HELP
    role = guide_role(store, target, match[2]) if match else None
    if setting is None and role is None:
        return None
    with store.connection(True) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS strategy_source(account TEXT PRIMARY KEY,source INTEGER)"
        )
        if setting:
            digit = setting[1]
            db.execute(
                "INSERT OR REPLACE INTO strategy_source VALUES(?,?)",
                (target.account, int(digit)),
            )
            return "默认攻略已设置为: " + digit
        configured = db.execute(
            "SELECT source FROM strategy_source WHERE account=?", (target.account,)
        ).fetchone()
    group = int(match[3] or (configured[0] if configured else 1))
    name, needs_element = role
    if needs_element:
        return "请选择：" + "、".join(f"{n}攻略{group}" for n in TRAVELERS)
    folder = store.path.parent / "strategy" / str(group)
    folder.mkdir(parents=True, exist_ok=True)
    cache = folder / (name + ".jpg")
    if cache.is_file() and not match[1]:
        return cache.read_bytes()
    tasks = [
        asyncio.to_thread(
            api,
            "https://bbs-api.mihoyo.com/post/wapi/getPostFullInCollection",
            gids=2,
            order_type=2,
            collection_id=i,
        )
        for i in COLLECTIONS[group - 1]
    ]
    responses = await asyncio.gather(*tasks, return_exceptions=True)
    available = [
        response["posts"]
        for response in responses
        if isinstance(response, dict) and isinstance(response.get("posts"), list)
    ]
    posts = [post for collection in available for post in collection]
    url = select_image(name, group, posts)
    if not official_image(url):
        if cache.is_file():
            return cache.read_bytes()
        if len(available) != len(responses):
            return "暂无攻略数据，请稍后再试"
        return f"暂无{name}攻略（{SOURCES[group-1]}）\n请尝试其他的攻略来源查询\n#攻略帮助，查看说明"
    try:
        raw = await asyncio.to_thread(read_public, url + OSS, 16 * 1024 * 1024)
        await asyncio.to_thread(identify, raw)
    except (OSError, ValueError):
        return cache.read_bytes() if cache.is_file() else "攻略图片暂不可用，请稍后再试"
    replace(cache, raw)
    return raw


MATERIAL_PATTERN = r"(?:更新)?[^#\s]{1,32}(?:突破|材料|素材|培养)"
MATERIAL_COMMAND = re.compile(r"(更新)?(.+?)(?:突破|材料|素材|培养)")
MATERIAL_COLLECTIONS = {
    "gs": (428421, 1164644, 1362644),
    "sr": (1998643, 2146693, 2279356),
}
MATERIAL_SPECIAL = {
    "雷电将军",
    "珊瑚宫心海",
    "菲谢尔",
    "托马",
    "八重神子",
    "九条裟罗",
    "辛焱",
    "神里绫华",
}
MATERIAL_OSS = (
    "?x-oss-process=image//resize,s_1000/quality,q_80/auto-orient,0/interlace,1/format,jpg"
)


def material_image(name: str, game: str, position: int, posts: list) -> str:
    """Use the fixed source's image field and slot on its first matching post."""
    for item in posts:
        post = item.get("post") or {}
        if name not in (post.get("subject") or ""):
            continue
        if game == "sr" and position < 2:
            images = post.get("images") or []
            index = (2, 0)[position]
            return images[index] if len(images) > index else ""
        images = item.get("image_list") or []
        index = (
            (2 if name in MATERIAL_SPECIAL else 1, 0, 2)[position]
            if game == "gs"
            else 0
        )
        return (images[index] or {}).get("url", "") if len(images) > index else ""
    return ""


def material_role(
    store: Store, target: Target, game: str, cmd: str
) -> tuple[str, str] | None:
    """Recognize an actual material-guide character in the requested game."""
    parts = MATERIAL_COMMAND.fullmatch(cmd)
    if not parts or game not in MATERIAL_COLLECTIONS:
        return None
    char = resolve_for_account(store, target.account, parts[2], game)
    return char if char and char[0] == game else None


async def material(
    store: Store, target: Target, game: str, cmd: str
) -> bytes | str | None:
    """Find the character material sheet in the three original collections."""
    char = material_role(store, target, game, cmd)
    if not char:
        return None
    role_id = char[1]
    if role_id in {"10000005", "10000007", "20000000", "8003", "8001"}:
        return "暂无主角素材"
    name = INDEX[game]["chars"][role_id]["name"]
    folder = store.path.parent / "material-guides" / game
    legacy = folder / (role_id + ".jpg")
    primary = folder / "primary" / legacy.name
    other = folder / "other" / legacy.name
    refresh = cmd.startswith("更新")
    if not refresh:
        if primary.is_file():
            return primary.read_bytes()
        if legacy.is_file() and not other.is_file():
            return legacy.read_bytes()
    endpoint = "https://bbs-api.mihoyo.com/post/wapi/getPostFullInCollection"
    failed = False
    for position, collection in enumerate(MATERIAL_COLLECTIONS[game]):
        cache = primary if position == 0 else other
        if position == 1 and not refresh and other.is_file():
            return other.read_bytes()
        try:
            response = await asyncio.to_thread(
                api, endpoint, response_limit=16 * 1024 * 1024,
                gids=2, order_type=2, collection_id=collection,
            )
        except (OSError, ValueError):
            failed = True
            continue
        if not isinstance(response, dict):
            failed = True
            continue
        url = material_image(name, game, position, response.get("posts") or [])
        if not official_image(url):
            continue
        try:
            raw = await asyncio.to_thread(read_public, url + MATERIAL_OSS, 16 * 1024 * 1024)
            await asyncio.to_thread(identify, raw)
        except (OSError, ValueError):
            continue
        cache.parent.mkdir(parents=True, exist_ok=True)
        replace(cache, raw)
        return raw
    for cache in (primary, other, legacy):
        if cache.is_file():
            return cache.read_bytes()
    return "暂无素材数据，请稍后再试" if failed else None
