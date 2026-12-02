"""Character nicknames and the genshin two-message editing flow."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .media import ROOT
from .store import Store
from .transport import ForwardText, Target

ROLE_NAMES = json.loads((ROOT / "engine/role-aliases.json").read_bytes())
BY_NAME = {
    game: {alias.casefold(): names for names in roles.values() for alias in names}
    for game, roles in ROLE_NAMES.items()
}
PATTERN = r"(?:(?:设置|配置).{1,50}(?:别名|昵称)|删除(?:别名|昵称).{1,50}|.{1,50}(?:别名|昵称))"
MIAO_PATTERN = (
    r"喵喵别名(?:帮助|(原神|星铁|崩铁)?"
    r"(?:(列表)|删除\s+(\S+)|设置\s+(\S+)\s+(\S+)))?"
)


def command(
    target: Target,
    store: Store,
    game: str,
    text: str,
    owner: bool,
    moderator: bool,
    permission: int,
    expect,
):
    """Handle the named role and keep the next edit scoped to the requester."""
    scope = "account:" + target.account
    edit = re.fullmatch(r"(?:设置|配置)(.+?)(?:别名|昵称)", text)
    delete = re.fullmatch(r"删除(?:别名|昵称)(.+)", text)
    listing = re.fullmatch(r"(.+?)(?:别名|昵称)", text)
    match = edit or delete or listing
    if not match or game not in BY_NAME:
        return None
    if (edit or delete) and not owner:
        if not target.group:
            return "禁止私聊设置角色别名"
        if permission == 2:
            return "暂无权限，只有主人才能操作"
        if permission == 1 and not moderator:
            return "暂无权限，只有管理员才能操作"
    name = match[1].strip()
    canonical = store.alias(scope, game, name)
    builtin = BY_NAME[game].get(canonical.casefold())
    if not builtin:
        return None
    if edit:
        expect(target, "alias", game, builtin[0])
        return f"请发送{name}别名，多个用空格隔开"
    if delete:
        with store.connection(True) as db:
            permitted = {alias for alias, _ in _alias_rows(db, scope, game, "genshin")}
            removed = _delete_alias(db, scope, game, name) if name in permitted else 0
        return (
            f"删除{builtin[0]}别名成功：{name}"
            if removed
            else "默认别名设置，不能删除！"
        )
    with store.connection() as db:
        extra = [
            alias
            for alias, role in _alias_rows(db, scope, game, "genshin")
            if role == builtin[0]
        ]
    names = list(dict.fromkeys([*builtin, *extra]))
    title = f"{builtin[0]}别名，{len(names)}个"
    numbered = "\n".join(f"{i}.{alias}" for i, alias in enumerate(names, 1))
    return ForwardText(title, (title, numbered))


def add(store: Store, target: Target, game: str, role: str, text: str) -> str:
    """Insert only new aliases, including when two users edit the same name."""
    added = []
    scope = "account:" + target.account
    with store.connection(True) as db:
        existing = set(_custom_aliases(db, scope, game))
        for word in text.split():
            word = re.sub(r"#|星铁|设置|配置|别名|昵称", "", word)
            if (
                not word
                or len(word) > 50
                or word.casefold() in BY_NAME[game]
                or word.lower() in existing
            ):
                continue
            if db.execute(
                "INSERT OR IGNORE INTO aliases VALUES(?,?,?,?)",
                (scope, game, word, role),
            ).rowcount:
                mark_alias_origin(db, scope, game, word, "genshin")
                existing.add(word.lower())
                added.append(word)
    return (
        "设置别名成功：" + "、".join(added) if added else "设置失败：别名错误或已存在"
    )


MIAO_HELP = """【喵喵自定义别名命令】
✅#喵喵别名原神设置 角色名 别名 - 原神角色添加别名
✅#喵喵别名星铁设置 角色名 别名 - 星铁角色添加别名
✅#喵喵别名设置 角色名 别名 - 自动判断游戏并设置别名
✅#喵喵别名原神删除 别名 - 删除原神自定义别名
✅#喵喵别名星铁删除 别名 - 删除星铁自定义别名
✅#喵喵别名删除 别名 - 自动判断游戏并删除别名
✅#喵喵别名列表 - 查看原神与星铁全部自定义别名
✅#喵喵别名原神列表 - 查看原神自定义别名
✅#喵喵别名星铁列表 - 查看星铁自定义别名

ℹ️ 角色名可输入标准名或已有别名，写入时自动转换为标准角色名
ℹ️ 命令添加的别名保存在本机器人，设置后立即生效。"""


def _canonical(index: dict, custom: dict[str, tuple[str, str]], name: str) -> str:
    key = name.strip().lower()
    if key in index["chars"]:
        return index["chars"][key]["name"]
    if key in custom:
        return custom[key][1]
    char_id = index["aliases"].get(key, "")
    return (index["chars"].get(char_id) or {}).get("name", "")


def _origins_exist(db) -> bool:
    return bool(
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='alias_origins'"
        ).fetchone()
    )


def mark_alias_origin(db, scope: str, game: str, name: str, origin: str) -> None:
    """Keep the two upstream alias management lists independent."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS alias_origins(
        owner TEXT, game TEXT, name TEXT, origin TEXT,
        PRIMARY KEY(owner,game,name))"""
    )
    db.execute(
        "INSERT OR REPLACE INTO alias_origins VALUES(?,?,?,?)",
        (scope, game, name, origin),
    )


def _alias_rows(db, scope: str, game: str, origin: str = "") -> list[tuple[str, str]]:
    if not origin or not _origins_exist(db):
        return db.execute(
            "SELECT name,target FROM aliases WHERE owner=? AND game=? ORDER BY rowid",
            (scope, game),
        ).fetchall()
    return db.execute(
        """SELECT a.name,a.target FROM aliases a LEFT JOIN alias_origins o
        USING(owner,game,name) WHERE a.owner=? AND a.game=?
        AND (o.origin=? OR o.origin IS NULL) ORDER BY a.rowid""",
        (scope, game, origin),
    ).fetchall()


def _delete_alias(db, scope: str, game: str, name: str) -> int:
    identity = scope, game, name
    removed = db.execute(
        "DELETE FROM aliases WHERE owner=? AND game=? AND name=?", identity
    ).rowcount
    if removed and _origins_exist(db):
        db.execute(
            "DELETE FROM alias_origins WHERE owner=? AND game=? AND name=?", identity
        )
    return removed


def _custom_aliases(
    db, scope: str, game: str, origin: str = ""
) -> dict[str, tuple[str, str]]:
    return {
        name.lower(): (name, role)
        for name, role in _alias_rows(db, scope, game, origin)
    }


def _import_aliases(
    store: Store,
    account: str,
    game: str,
    entries: list[tuple[str, str]],
    origin: str,
) -> int:
    """Reserve a case-insensitive migration identity shared by both source files."""
    if not entries:
        return 0
    scope = "account:" + account
    count = 0
    with store.connection(True) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS migration_receipts(key TEXT PRIMARY KEY)"
        )
        existing = _custom_aliases(db, scope, game)
        for name, role in entries:
            key = name.lower()
            previous, receipt = (
                json.dumps(
                    [kind, scope, game, key], ensure_ascii=False, separators=(",", ":")
                )
                for kind in ("miao-alias", "character-alias")
            )
            new = db.execute(
                "INSERT OR IGNORE INTO migration_receipts VALUES(?)", (receipt,)
            ).rowcount
            if (
                not new
                or key in existing
                or db.execute(
                    "SELECT 1 FROM migration_receipts WHERE key=?", (previous,)
                ).fetchone()
            ):
                continue
            db.execute("INSERT INTO aliases VALUES(?,?,?,?)", (scope, game, name, role))
            mark_alias_origin(db, scope, game, name, origin)
            count += 1
    return count


def import_miao_aliases(store: Store, account: str, root: Path) -> int:
    """Import the fixed plugin's two alias files without replacing local edits."""
    from .character_card import INDEX

    count = 0
    for game in ("gs", "sr"):
        path = root / f"plugins/miao-plugin/config/alias_{game}.cfg"
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError):
            continue
        incoming: dict[str, tuple[str, str]] = {}
        for line in lines:
            match = re.fullmatch(r"([^：:]+)[：:](.*)", line.strip())
            if not match or not (role := _canonical(INDEX[game], incoming, match[1])):
                continue
            for raw in re.split("[,，]", match[2]):
                if name := raw.strip():
                    incoming[name.lower()] = (name, role)
        count += _import_aliases(store, account, game, list(incoming.values()), "miao")
    return count


def import_genshin_aliases(store: Store, account: str, rows: object) -> int:
    """Import valid aliases from genshin's role.name.yaml."""
    if not isinstance(rows, dict):
        return 0
    count = 0
    for game, roles in BY_NAME.items():
        entries = []
        for role, names in rows.items():
            if not isinstance(role, str) or not isinstance(names, list):
                continue
            if builtin := roles.get(role.casefold()):
                entries.extend(
                    (name, builtin[0])
                    for name in names
                    if isinstance(name, str) and name and name.casefold() not in roles
                )
        count += _import_aliases(store, account, game, entries, "genshin")
    return count


def miao_command(store: Store, target: Target, cmd: str):
    """Apply Miao aliases atomically, preserving built-in names in each game."""
    from .character_card import INDEX

    match = re.fullmatch(MIAO_PATTERN, cmd)
    if not match:
        return None
    hint, listing, remove, role, alias = match.groups()
    if not (listing or remove or role):
        return MIAO_HELP
    games = ("gs", "sr") if not hint else (("gs",) if hint == "原神" else ("sr",))
    scope = "account:" + target.account
    with store.connection(write=not listing) as db:
        entries = {
            g: _custom_aliases(db, scope, g, "miao" if listing or remove else "")
            for g in games
        }
        if listing:

            def format_group(g):
                label = "原神" if g == "gs" else "星铁"
                grouped = {}
                for alias, role in entries[g].values():
                    grouped.setdefault(role, []).append(alias)
                return (
                    (
                        "【"
                        + label
                        + "自定义别名】\n"
                        + "\n".join(
                            role + "：" + "，".join(names)
                            for role, names in grouped.items()
                        )
                    )
                    if grouped
                    else "暂无" + label + "自定义别名"
                )

            if len(games) == 1:
                return format_group(games[0])
            messages = [format_group(g) for g in games]

            async def replies():
                for text in messages:
                    yield text

            return replies()
        if remove:
            key = remove.lower()
            found = [g for g in games if key in entries[g]]
            if len(found) > 1:
                return "检测到该别名在原神与星铁的自定义配置中均存在，请使用 #喵喵别名原神删除 或 #喵喵别名星铁删除 精确删除"
            if not found:
                return "不存在该别名，或该别名为预设，不支持删除"
            _delete_alias(db, scope, found[0], entries[found[0]][key][0])
            return f"别名「{remove}」删除成功"

        found = {
            g: canonical
            for g in games
            if (canonical := _canonical(INDEX[g], entries[g], role))
        }
        if not hint and len(found) > 1:
            return "检测到该角色名在原神与星铁的别名配置中均存在，建议使用#喵喵别名原神/星铁设置 的命令精确设置别名"
        if not hint and not found:
            return "未找到该角色"
        if re.search(r"[,，:：\s]", alias):
            return "别名不能为空，且不能包含逗号、冒号或空格"
        if re.fullmatch(r"[0-9]+", alias):
            return "别名不能为纯数字，避免与角色ID冲突"
        if not found:
            return "未找到该角色"
        game, name = next(iter(found.items()))
        taken = _canonical(INDEX[game], entries[game], alias)
        if taken == name:
            return f"「{name}」已拥有别名「{alias}」，无需重复添加"
        if taken:
            return f"别名「{alias}」已被角色「{taken}」使用，请更换别名"
        db.execute("INSERT INTO aliases VALUES(?,?,?,?)", (scope, game, alias, name))
        mark_alias_origin(db, scope, game, alias, "miao")
        return f"{name}：{alias} 添加成功。"
