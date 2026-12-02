"""Public season rules for the Imaginarium Theater character roster."""

from __future__ import annotations

import json
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import Request, build_opener

from .calendar import replace
from .gacha_link import DirectOnly

PATTERN = r"202\d{3}(?:幻想真境剧诗|幻想|真境|剧诗)(?:角色|练度)(?:汇总|统计|列表)"
ELEMENTS = {
    "Wind": "anemo",
    "Rock": "geo",
    "Elec": "electro",
    "Grass": "dendro",
    "Water": "hydro",
    "Fire": "pyro",
    "Ice": "cryo",
}
CHINESE = dict(zip(ELEMENTS.values(), "风岩雷草水火冰"))
ROOMS = ("第三幕", "第六幕", "第八幕", "第十幕", "圣牌挑战 I", "圣牌挑战 II")
SOURCES = {1: "HomDGCat", 2: "BWiki", 3: "hakush.in", 4: "nanoka.cc"}
DEFAULT_SOURCE = 4
ELEMENT_NUMBERS = {
    2: "pyro",
    3: "hydro",
    4: "dendro",
    5: "electro",
    6: "cryo",
    7: "anemo",
    8: "geo",
}
BWIKI_ORIGIN = "https://wiki.biligame.com"
BWIKI_PAGE = BWIKI_ORIGIN + "/ys/" + quote("幻想真境剧诗")


class TheaterError(ValueError):
    """A public theater source could not answer the request."""


class _OutsideSeason(Exception):
    def __init__(self, count: int) -> None:
        self.count = count


def _check_season(index: int, seasons: object) -> None:
    if not isinstance(seasons, (list, dict)) or not seasons:
        raise ValueError("剧诗目录无效")
    if not 0 <= index < len(seasons):
        raise _OutsideSeason(len(seasons))


def _detail(url: str) -> dict:
    try:
        return json.loads(read(url))
    except HTTPError as error:
        if error.code == 404:
            return {}
        raise


def read(url: str) -> bytes:
    with build_opener(DirectOnly()).open(
        Request(url, headers={"User-Agent": "MaiBot-Yunzai"}), timeout=6
    ) as response:
        data = response.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise ValueError("幻想数据库响应超出大小限制")
    return data


def homdgcat(index: int) -> dict:
    source = read("https://homdgcat.wiki/gi/CH/maze.js").decode("utf8")

    def declaration(name):
        start = re.search(r"\bvar\s+" + name + r"\s*=\s*", source)
        if not start:
            raise ValueError("幻想数据库格式已变化")
        return json.JSONDecoder().raw_decode(source, start.end())[0]

    seasons = declaration("_overall")
    _check_season(index, seasons)
    season = seasons[index] or {}
    levels, monsters = declaration("_mp"), declaration("_mons")
    bosses = []
    for title, (i, j) in zip(ROOMS, ((0, 2), (1, 2), (2, 1), (3, 1), (4, 0), (4, 1))):
        try:
            room = season["Chambers"][i][j]
            ids = levels[str(room["Configs"][0])]
            names = [re.sub(r"<[^>]*>", "", monsters[str(n)]["Name"]) for n in ids]
            bosses.append(title + "：" + "、".join(names) + f"（{room['Time']}）")
        except (TypeError, KeyError, IndexError):
            continue
    return {
        "initial": [int(item["ID"]) + 10000000 for item in season.get("Initial", [])],
        "invite": [int(item["ID"]) + 10000000 for item in season.get("Invitation", [])],
        "elements": [
            ELEMENTS[item] for item in season.get("Elem", []) if item in ELEMENTS
        ],
        "bosses": bosses,
    }


class BWikiSections(HTMLParser):
    """Read the content immediately following the four headings used upstream."""

    blocks = {"每期详情": "div", "限定元素": "p", "开幕角色": "p", "特邀角色": "p"}

    def __init__(self) -> None:
        super().__init__()
        self.sections = {title: [] for title in self.blocks}
        self.heading = False
        self.section = ""
        self.depth = 0
        self.anchor: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "h2":
            self.heading = True
            self.section = ""
            self.depth = 0
        if self.heading:
            title = values.get("id")
            if title in self.blocks:
                self.section = title
            return
        if not self.section:
            return
        if tag == self.blocks[self.section]:
            self.depth += 1
        if not self.depth:
            return
        if tag == "a" and self.section == "每期详情" and values.get("href"):
            self.sections[self.section].append(values["href"])
        elif tag == "img" and self.section == "限定元素":
            match = re.fullmatch(r"卡牌UI-元素-(.)\.png", values.get("alt") or "")
            if match:
                self.sections[self.section].append(match[1])
        elif tag == "a" and self.section in {"开幕角色", "特邀角色"}:
            self.anchor = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "h2":
            self.heading = False
        elif tag == "a" and self.anchor is not None and self.section:
            self.sections[self.section].append("".join(self.anchor).strip())
            self.anchor = None
        elif self.depth and tag == self.blocks[self.section]:
            self.depth -= 1
            if not self.depth:
                self.section = ""
                self.anchor = None

    def handle_data(self, data: str) -> None:
        if self.anchor is not None:
            self.anchor.append(data)


def bwiki(index: int) -> dict:
    listing = BWikiSections()
    listing.feed(read(BWIKI_PAGE).decode("utf8"))
    links = list(
        dict.fromkeys(
            href for href in listing.sections["每期详情"] if "action=edit" not in href
        )
    )
    _check_season(index, links)
    link = urljoin(BWIKI_PAGE, links[index])
    parts = urlsplit(link)
    if (
        parts.scheme != "https"
        or parts.netloc != "wiki.biligame.com"
        or not parts.path.startswith("/ys/")
    ):
        raise ValueError("BWiki 剧诗链接无效")
    article = BWikiSections()
    try:
        article.feed(read(link).decode("utf8"))
    except HTTPError as error:
        if error.code != 404:
            raise
    from .character_card import resolve

    def ids(title: str) -> list[int]:
        return [
            int(role[1])
            for name in article.sections[title]
            if (role := resolve(name, "gs")) and role[0] == "gs"
        ]

    elements = {label: key for key, label in CHINESE.items()}
    return {
        "initial": ids("开幕角色"),
        "invite": ids("特邀角色"),
        "elements": [
            elements[label]
            for label in article.sections["限定元素"]
            if label in elements
        ],
        "bosses": [],
    }


def hakush(index: int) -> dict:
    source = "https://api.hakush.in/gi/data"
    _check_season(index, json.loads(read(source + "/rolecombat.json")))
    raw = _detail(f"{source}/zh/rolecombat/{index + 3}.json")
    data = raw.get("AvatarConfig") or {}
    configs = list(raw.get("DifficultyConfig", {}).values())
    bosses = []
    if configs:
        rooms = configs[-1].get("Room", {})
        for title, room in zip(ROOMS, ("3", "6", "8", "10")):
            monsters = rooms.get(room, {}).get("MonsterPreviewList", [])
            if monsters:
                bosses.append(title + "：" + "、".join(row["Name"] for row in monsters))
    return {
        "initial": [int(row["Id"]) for row in data.get("BuffAvatarList", [])],
        "invite": [int(uid) for uid in data.get("InviteAvatarList", [])],
        "elements": [
            ELEMENT_NUMBERS[i]
            for i in data.get("ElementList", [])
            if i in ELEMENT_NUMBERS
        ],
        "bosses": bosses,
    }


def nanoka(index: int) -> dict:
    version = json.loads(read("https://static.nanoka.cc/manifest.json"))["gi"]["latest"]
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,60}", version):
        raise ValueError("幻想数据库版本标识无效")
    source = f"https://static.nanoka.cc/gi/{version}"
    _check_season(index, json.loads(read(source + "/rolecombat.json")))
    raw = _detail(f"{source}/zh/rolecombat/{index + 3}.json")
    data = raw.get("avatar_config") or {}
    bosses = []
    configs = list(raw.get("difficulty_config", {}).values())
    if configs:
        for label, key, room in zip(
            ROOMS, ["room"] * 4 + ["hard_room"] * 2, ("3", "6", "8", "10", "4", "7")
        ):
            rows = (
                configs[-1].get(key, {}).get(room, {}).get("monster_preview_list", [])
            )
            if rows:
                bosses.append(label + "：" + "、".join(str(m["name"]) for m in rows))
    return {
        "initial": [int(v["id"]) for v in data.get("buff_avatar_list", [])],
        "invite": [int(v) for v in data.get("invite_avatar_list", [])],
        "elements": [
            ELEMENT_NUMBERS[i]
            for i in data.get("element_list", [])
            if i in ELEMENT_NUMBERS
        ],
        "bosses": bosses,
    }


def complete(data: object) -> bool:
    return (
        isinstance(data, dict)
        and all(
            isinstance(data.get(key), list) and data[key]
            for key in ("initial", "invite", "elements")
        )
        and all(type(uid) is int for key in ("initial", "invite") for uid in data[key])
        and all(isinstance(key, str) and key in CHINESE for key in data["elements"])
        and isinstance(data.get("bosses"), list)
        and all(isinstance(line, str) for line in data["bosses"])
    )


def season(directory: Path, month: str, source: int = DEFAULT_SOURCE) -> dict:
    if not re.fullmatch(r"[0-9]{6}", month):
        raise ValueError("请使用从 202407 开始的有效月份")
    year, number = int(month[:4]), int(month[4:])
    index = (year - 2024) * 12 + number - 7
    if not 1 <= number <= 12:
        raise ValueError("请使用从 202407 开始的有效月份")
    if type(source) is not int or source not in SOURCES:
        raise ValueError("幻想数据库请选择 1 至 4")
    path = directory / str(source) / (month + ".json")
    cached = None
    try:
        loaded = json.loads(path.read_bytes())
        if complete(loaded):
            cached = loaded
            if time.time() - path.stat().st_mtime < 86400:
                return cached
    except (OSError, ValueError):
        pass
    fetch = (homdgcat, bwiki, hakush, nanoka)[source - 1]
    name = SOURCES[source]
    try:
        result = fetch(index)
    except _OutsideSeason as error:
        if cached:
            return cached
        year, month_index = divmod(2024 * 12 + 6 + error.count - 1, 12)
        raise TheaterError(
            f"当前月份不在 {name} 数据库中，请考虑在设置中更换幻想数据库\n"
            f"{name} 数据库目前可供查询的月份：202407 - {year}{month_index + 1:02d}"
        ) from None
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        if cached:
            return cached
        raise TheaterError(f"请求 {name} 数据库出错") from None
    if complete(result):
        path.parent.mkdir(parents=True, exist_ok=True)
        replace(path, json.dumps(result).encode())
        return result
    if cached:
        return cached
    raise TheaterError(
        f"在 {name} 数据库中查询当前月份未获取到开幕角色、特邀角色、限制元素，"
        "请考虑联系管理员更换数据源"
    )


def description(rules: dict) -> str:
    names = json.loads(
        (Path(__file__).resolve().parents[1] / "engine/role-aliases.json").read_bytes()
    )["gs"]

    def labels(ids):
        return "、".join(names.get(str(i), [str(i)])[0] for i in ids)

    return "\n".join(
        [
            "限制元素：" + "、".join(CHINESE[k] for k in rules["elements"]),
            "开幕角色：" + labels(rules["initial"]),
            "特邀角色：" + labels(rules["invite"]),
            *rules["bosses"],
        ]
    )
