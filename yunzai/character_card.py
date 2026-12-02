"""Character cards, relationship preferences and original-picture replies."""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from PIL import Image

from .media import MiaoView, ROOT, asset_bytes
from .gallery import Gallery
from .store import Store
from .transport import Target, reply_id

INDEX = json.loads((ROOT / "engine/card-aliases.json").read_text(encoding="utf-8"))
RELATIONS = {
    "wife": (0, "老婆 媳妇 妻子 娘子 宝贝"),
    "husband": (1, "老公 丈夫 夫君 郎君 死鬼"),
    "gf": (0, "女朋友 女友 女神 女王 女票"),
    "bf": (1, "男朋友 男友 男神 男票"),
    "daughter": (2, "女儿 闺女 小宝贝"),
    "son": (3, "儿子 犬子"),
}
NAMES = {word: kind for kind, (_, words) in RELATIONS.items() for word in words.split()}
RELATION = re.compile(
    r"("
    + "|".join(sorted(NAMES, key=len, reverse=True))
    + r")\s*(设置|选择|指定|添加|列表|查询|是谁|是|照片|相片|图片|写真|图像)?\s*([^\d]*)\s*\d*"
)
ORIGINAL = re.compile(r"#?(?:获取|给我|我要|求|发|发下|发个|发一下)?原图(?:吧|呗)?")
PHOTO_COMMAND = re.compile(
    r"(?P<prefix>[#*]|喵喵)?(?P<game>星铁|原神)?(?P<name>.+?)(?:照片|写真|图片|图像)"
)
PHOTO = ("照片", "相片", "图片", "写真", "图像")
CARD_SUFFIXES = ("相片", "卡片")
CARD_UID = re.compile(r"(?:18\d{8}|[1-9]\d{8})")
RELATION_EDIT = {"设置", "选择", "指定", "添加"}
RELATION_QUERY = {"查询", "列表", "是", "是谁"}
TRAVELER_NAME = re.compile(r"旅行者|主角?|空|荧|爷")
TRAVELER_ELEMENTS = frozenset(
    "anemo 风 蒙德 geo 岩 璃月 electro 雷 电 雷电 稻妻 dendro 草 须弥 "
    "pyro 火 纳塔 hydro 水 枫丹 cryo 冰 至冬".split()
)
EMPTY = "在当前米游社公开展示的角色中未能找到适合展示的角色.."


def resolve(name: str, game: str) -> tuple[str, str] | None:
    """Resolve an alias using the same game preference as the pinned character model."""
    for candidate in dict.fromkeys((game, "gs", "sr")):
        if candidate in INDEX:
            char_id = INDEX[candidate]["aliases"].get(name.strip().lower())
            if char_id:
                return candidate, char_id
    return None


def _is_elemental_traveler(name: str) -> bool:
    remaining, removed = TRAVELER_NAME.subn("", name)
    return removed > 0 and remaining in TRAVELER_ELEMENTS


def _resolve_custom(
    name: str, game: str, aliases: dict[str, dict[str, str]]
) -> tuple[str, str] | None:
    key = name.strip().lower()
    if game == "gs" and _is_elemental_traveler(key):
        return "gs", "20000000"
    for candidate in dict.fromkeys((game, "gs", "sr")):
        if candidate not in INDEX:
            continue
        index = INDEX[candidate]
        if key in index["chars"]:
            return candidate, key
        if role := aliases.get(candidate, {}).get(key):
            role = role.strip().lower()
            if candidate == "gs" and _is_elemental_traveler(role):
                return "gs", "20000000"
            char_id = role if role in index["chars"] else index["aliases"].get(role)
            if char_id:
                return candidate, char_id
        if char_id := index["aliases"].get(key):
            return candidate, char_id
    return None


def resolve_for_account(
    store: Store, account: str, name: str, game: str
) -> tuple[str, str] | None:
    """Resolve the role in game order, considering this robot's custom names."""
    return _resolve_custom(name, game, store.character_aliases(account))


def illustration(name: str, extra: bool) -> dict | None:
    """Choose an original or owner-installed character illustration, preserving its aspect ratio."""
    root = Path(os.getenv("YUNZAI_MIAO_RESOURCES", ROOT / "engine/visuals")).resolve()
    choices = []
    for char in ("空", "荧") if name == "旅行者" else (name,):
        folders = [
            Path("character-img") / char,
            Path("miao-res-plus/character-img") / char,
        ]
        for folder in [
            *folders,
            folders[0] / "upload",
            *([f / "se" for f in folders] if extra else []),
        ]:
            directory = (root / folder).resolve()
            if directory.is_relative_to(root) and directory.is_dir():
                choices.extend(
                    p
                    for p in directory.iterdir()
                    if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
                    and p.resolve().is_relative_to(root)
                    and p.is_file()
                )
    if not choices:
        return None
    path = random.choice(choices)
    with Image.open(path) as image:
        width, height = image.size
    return {
        "img": path.relative_to(root).as_posix(),
        "width": width,
        "height": height,
        "mode": "left" if width > height else "bottom",
    }


class CharacterCards:
    def __init__(self, store: Store):
        self.store = store
        self.gallery = Gallery(store)
        with store.connection(True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS relations(owner TEXT, kind TEXT, names TEXT,
                        PRIMARY KEY(owner,kind))"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS originals(account TEXT,peer TEXT,message TEXT,
                        image TEXT,expires INTEGER,PRIMARY KEY(account,peer,message))"""
            )

    def photo_character(self, target: Target, text: str) -> tuple[str, str] | None:
        """Resolve the standalone wiki picture command without asking for a UID."""
        match = PHOTO_COMMAND.fullmatch(text)
        if not match:
            return None
        name = match["name"].strip()
        game = (
            "sr"
            if match["game"] == "星铁"
            or "开拓者" in name
            or (match["prefix"] == "*" and match["game"] != "原神")
            else "gs"
        )
        return resolve_for_account(self.store, target.account, name, game)

    def photo(
        self, target: Target, character: tuple[str, str], extra: bool
    ) -> bytes | str:
        """Return original bytes from the character illustration pool."""
        game, char_id = character
        name = INDEX[game]["chars"][char_id]["name"]
        try:
            bg = self.gallery.choose(
                target.account, game, char_id, "card", illustration(name, extra)
            )
            return self.gallery.read(target.account, bg["img"]) if bg else "暂无图片"
        except (OSError, ValueError):
            return "暂无图片"

    @staticmethod
    def reply_ids(parts: list) -> list[str]:
        return [mid for part in parts if (mid := reply_id(part))]

    def original_asset(self, target: Target, ids: list[str]) -> str | None:
        if not ids:
            return None
        with self.store.connection() as db:
            for mid in ids:
                row = db.execute(
                    "SELECT image FROM originals WHERE account=? AND peer=? AND message=? AND expires>?",
                    (target.account, self.peer(target), mid, int(time.time())),
                ).fetchone()
                if row:
                    return row[0]
        return None

    def has_original_reference(self, target: Target, ids: list[str]) -> bool:
        if not ids:
            return False
        with self.store.connection() as db:
            return db.execute(
                """SELECT 1 FROM originals WHERE account=? AND peer=?
                AND expires>? AND message IN (SELECT value FROM json_each(?)) LIMIT 1""",
                (target.account, self.peer(target), int(time.time()) - 7 * 86400, json.dumps(ids)),
            ).fetchone() is not None

    def original(
        self, target: Target, parts: list, allowed: bool, panel_allowed: bool = True
    ) -> bytes | str | None:
        ids = self.reply_ids(parts)
        image = self.original_asset(target, ids)
        expired = "消息太过久远了，俺也忘了原图是啥了，下次早点来吧~"
        if image is None:
            return expired if self.has_original_reference(target, ids) else None
        panel = image.startswith("panel:")
        if panel and not panel_allowed:
            return "已禁止获取面板原图..."
        if not panel and not allowed:
            return "已禁止获取角色原图..."
        try:
            return self.gallery.read(target.account, image.removeprefix("panel:"))
        except (OSError, ValueError):
            return expired

    @staticmethod
    def peer(target: Target) -> str:
        return "g:" + target.group if target.group else "u:" + target.user

    def remember(self, target: Target, ids: list[str], image: str) -> None:
        stamp = int(time.time())
        with self.store.connection(True) as db:
            # Keep only the receipt metadata for a short period after the image expires.
            db.execute("DELETE FROM originals WHERE expires<=?", (stamp - 7 * 86400,))
            db.executemany(
                "INSERT OR REPLACE INTO originals VALUES(?,?,?,?,?)",
                [
                    (target.account, self.peer(target), str(mid), image, stamp + 10800)
                    for mid in ids
                    if mid
                ],
            )

    def selection(
        self, target: Target, terms: re.Match, game: str
    ) -> tuple[str, list[str]] | str | None:
        keyword, action, param = terms.groups()
        kind = NAMES[keyword]
        category, words = RELATIONS[kind]
        label = words.split()[0]
        action, param = action or "", param.strip()
        owner = target.owner
        aliases = (
            self.store.character_aliases(target.account)
            if action in RELATION_EDIT
            else {}
        )
        with self.store.connection(True) as db:
            row = db.execute(
                "SELECT names FROM relations WHERE owner=? AND kind=?", (owner, kind)
            ).fetchone()
            names = json.loads(row[0]) if row else []
            if action in RELATION_EDIT:
                requested = [x.strip() for x in re.split("[,，、;；]", param)]
                if set(requested) & {"全部", "任意", "随机", "全都要"}:
                    names = ["随机"]
                else:
                    found = [_resolve_custom(name, game, aliases) for name in requested]
                    chars = [
                        INDEX[g]["chars"][key]
                        for item in found
                        if item
                        for g, key in [item]
                    ]
                    names = list(
                        dict.fromkeys(
                            [c["name"] for c in chars if category in c["types"]]
                            + (names if action == "添加" else [])
                        )
                    )
                if not names:
                    return f"在可选的{label}列表中未能找到 {param} ~"
                db.execute(
                    "INSERT OR REPLACE INTO relations VALUES(?,?,?)",
                    (owner, kind, json.dumps(names, ensure_ascii=False)),
                )
                return label + "已经设置：" + "，".join(names)
            if param:
                return None
            if action in RELATION_QUERY:
                return (
                    ("你的" + label + "是：" + "，".join(names))
                    if names
                    else f"尚未设置，回复#{label}设置+角色名 来设置，如果设置多位请用逗号间隔"
                )
        return action, names

    def named_card(
        self, target: Target, game: str, plain: str
    ) -> tuple[str, tuple[str, str] | None]:
        suffix = next((part for part in CARD_SUFFIXES if plain.endswith(part)), "")
        name = plain.removesuffix(suffix) if suffix else plain
        name = re.sub(r"#|老婆|老公|卡片", "", name)
        return suffix, resolve_for_account(self.store, target.account, name, game)

    def matches_card(
        self, target: Target, game: str, text: str, *, named_only: bool = False
    ) -> bool:
        """Check consumption without changing relations or refreshing game data."""
        if self.relation_terms(text):
            return not named_only
        if len(text) > 50:
            return False
        plain = CARD_UID.sub("", text, count=1).strip()
        return bool(self.named_card(target, game, plain)[1])

    @staticmethod
    def relation_terms(text: str) -> re.Match | None:
        terms = RELATION.fullmatch(text)
        if terms and (terms[2] in RELATION_EDIT or not terms[3].strip()):
            return terms
        return None

    @staticmethod
    def relation_choice(names: list[str], game: str) -> tuple[str, str] | None:
        if names and names[0] != "随机":
            return resolve(random.choice(names), game)
        return None

    async def display(
        self,
        service,
        target: Target,
        game: str,
        text: str,
        extra: bool,
        poke: bool = False,
        *,
        mentioned_user: str = "",
    ):
        """Refresh only recognized card requests using the owner's selected game account."""
        relation = None if poke else self.relation_terms(text)
        uid_match = CARD_UID.search(text)
        uid = uid_match[0] if uid_match else ""
        plain = text.replace(uid, "").strip() if uid else text
        if relation:
            context = await asyncio.to_thread(self.selection, target, relation, game)
            if not isinstance(context, tuple):
                return context
            action, names = context
            chosen = self.relation_choice(names, game)
        elif poke:
            context, chosen = ("", []), None
        else:
            action, chosen = self.named_card(target, game, plain)
            if chosen is None:
                return None
            context = action, []
        if chosen:
            game = chosen[0]
        if mentioned_user and not uid:
            other = replace(target, data_user=mentioned_user)
            uid = next(iter(self.store.bindings(other.owner, game)), "")
            if not uid:
                return "对方尚未绑定该游戏的UID"
        uid = uid or next(iter(self.store.bindings(target.owner, game)), "")
        fresh = await service.recent_roster(
            target, game, uid, 3600 if poke or relation else 120
        )
        return await asyncio.to_thread(
            self.command, target, game, text, extra, poke, fresh,
            prepared=(uid, context[0], chosen),
        )

    def command(
        self,
        target: Target,
        game: str,
        text: str,
        extra: bool = False,
        poke: bool = False,
        fresh: dict | None = None,
        *,
        prepared: tuple[str, str, tuple[str, str] | None] | None = None,
    ) -> MiaoView | bytes | str | None:
        """Resolve an exact card or relationship command before opening any game session."""
        terms = None if poke else self.relation_terms(text)
        if not (poke or terms or len(text) <= 50):
            return None
        if prepared is not None:
            uid, action, chosen = prepared
        else:
            uid_match = CARD_UID.search(text)
            uid = uid_match[0] if uid_match else ""
            plain = text.replace(uid, "").strip() if uid else text
            context = self.selection(target, terms, game) if terms else None
            if terms and not isinstance(context, tuple):
                return context
            action, names = context or ("", [])
            if not (terms or poke):
                action, chosen = self.named_card(target, game, plain)
                if not chosen:
                    return None
            else:
                chosen = self.relation_choice(names, game)
        char_id = ""
        if chosen:
            game, char_id = chosen
        uid = uid or next(iter(self.store.bindings(target.owner, game)), "")
        if not uid:
            return "请先使用 #绑定UID数字 绑定游戏账号"
        avatars = {**self.store.avatars(game, uid), **(fresh or {})}
        if not char_id:
            available = [
                i
                for i in avatars
                if i in INDEX[game]["chars"]
                and (
                    poke
                    or RELATIONS[NAMES[terms[1]]][0] in INDEX[game]["chars"][i]["types"]
                )
            ]
            if not available:
                return EMPTY
            char_id = random.choice(available)
        name = INDEX[game]["chars"][char_id]["name"]
        bg = self.gallery.choose(
            target.account, game, char_id, "card", illustration(name, extra)
        )
        if not bg:
            return name + "暂无角色图片"
        if action in PHOTO:
            return self.gallery.read(target.account, bg["img"])
        return MiaoView(
            "card",
            {
                "game": game,
                "uid": uid,
                "id": char_id,
                "avatar": avatars.get(char_id),
                "bg": bg,
            },
        )
