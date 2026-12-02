"""Apply the relevant legacy group overrides and import normalized rank data."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from ipaddress import IPv6Address
from pathlib import Path
from urllib.parse import urlsplit

from .rankings import Rankings
from .store import Store, UID

GROUP_KEYS = {
    "groupCD",
    "singleCD",
    "onlyReplyAt",
    "botAlias",
    "imgMaxSize",
    "imgAddLimit",
    "addLimit",
    "addReply",
    "addPrivate",
    "addAt",
    "addRecall",
    "enable",
    "disable",
    "count",
    "delMsg",
    "LimitSeparate",
}
DEFAULT_COOKIE_GUIDE = "https://docs.qq.com/doc/DUWNVQVFTU3liTVlO"
MYS_SETTINGS_PATHS = (
    "plugins/genshin/config/mys.set.yaml",
    "plugins/genshin/defSet/mys/set.yaml",
)


def rank_snapshot(
    store: Store, account: str, snapshot: dict, *, group: str | None = None
) -> int:
    """Merge ranks and UID owners, leaving existing associations in place."""
    if snapshot.get("version") != 1:
        raise ValueError("不支持的群排行快照版本")
    groups = snapshot["groups"]
    if group is not None:
        groups = {group: groups[group]} if group in groups else {}
    Rankings(store, upgrade_legacy=group is None)
    owners = snapshot.get("uid_owners", {}) if group is None else {}
    if not isinstance(owners, dict):
        raise ValueError("排行 UID 归属格式异常")
    added = 0
    with store.connection(True) as db:
        for uid, qq in owners.items():
            if not isinstance(uid, str) or not UID.fullmatch(uid):
                raise ValueError("排行 UID 格式异常")
            metadata = qq if isinstance(qq, dict) else {"qq": qq}
            qq = str(metadata.get("qq", ""))
            flag = metadata.get("credential_rank", False)
            expires = metadata.get("expires")
            if not isinstance(flag, bool) or (
                expires is not None and type(expires) is not int
            ):
                raise ValueError("排行归属元数据格式异常")
            if not re.fullmatch(r"[1-9][0-9]*", qq):
                raise ValueError("排行 QQ 格式异常")
            db.execute(
                """INSERT INTO rank_uid_owners(account,uid,qq,credential_rank,expires)
                VALUES(?,?,?,?,?) ON CONFLICT(account,uid) DO UPDATE SET
                credential_rank=excluded.credential_rank,expires=excluded.expires
                WHERE rank_uid_owners.qq=excluded.qq AND rank_uid_owners.expires IS NULL
                AND rank_uid_owners.credential_rank=0 AND excluded.credential_rank=1""",
                (account, uid, qq, int(flag), expires),
            )
        for group_id, data in groups.items():
            if not group_id.isdecimal():
                raise ValueError("群排行快照格式异常")
            db.execute(
                "INSERT OR IGNORE INTO rank_groups VALUES(?,?,?,?)",
                (
                    account,
                    group_id,
                    int(data.get("enabled", True)),
                    data.get("started") or int(time.time()),
                ),
            )
            for char, uids in data["members"].items():
                if not re.fullmatch(r"\d{4}|\d{8}", char):
                    raise ValueError("排行角色 ID 格式异常")
                game = "sr" if len(char) == 4 else "gs"
                for uid in uids:
                    if not UID.fullmatch(uid):
                        raise ValueError("排行 UID 格式异常")
                    db.execute(
                        "INSERT OR IGNORE INTO rank_users VALUES(?,?,?,?)",
                        (account, group_id, game, uid),
                    )
                    added += db.execute(
                        "INSERT OR IGNORE INTO rank_members VALUES(?,?,?,?,?)",
                        (account, group_id, game, uid, char),
                    ).rowcount
    return added


def group_schema(store: Store) -> None:
    with store.connection(True) as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS legacy_groups(account TEXT,grp TEXT,settings TEXT,
            PRIMARY KEY(account,grp))"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS legacy_cookie_guides(
            account TEXT PRIMARY KEY, url TEXT NOT NULL)"""
        )


def _guide_url(raw: object) -> str | None:
    """Return a standalone HTTP(S) address suitable for inclusion in QQ text."""
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if re.search(r"""[\s\x00-\x1f\x7f<>"\\]""", value):
        return None
    try:
        parsed = urlsplit(value)
        port = parsed.port
        host = parsed.hostname
        if (
            parsed.scheme not in {"http", "https"}
            or not host
            or parsed.username is not None
            or (port is not None and port == 0)
        ):
            return None
        if ":" in host:
            IPv6Address(host)
            if not re.fullmatch(r"\[[^\]]+\](?::[0-9]+)?", parsed.netloc):
                return None
        else:
            label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
            if not re.fullmatch(
                rf"{label}(?:\.{label})*\.?", host.encode("idna").decode("ascii")
            ):
                return None
    except ValueError:
        return None
    return value


def cookie_guide(store: Store, account: str) -> str:
    """Use the bot's imported binding guide or the fixed genshin default."""
    with store.connection() as db:
        if db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='legacy_cookie_guides'"
        ).fetchone():
            row = db.execute(
                "SELECT url FROM legacy_cookie_guides WHERE account=?", (account,)
            ).fetchone()
            if row and (url := _guide_url(row[0])):
                return url
    return DEFAULT_COOKIE_GUIDE


def _mys_settings(root: Path) -> Iterator[dict]:
    """Read the old user override before the copy of upstream defaults."""
    import yaml

    for relative in MYS_SETTINGS_PATHS:
        try:
            data = yaml.safe_load((root / relative).read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, yaml.YAMLError):
            continue
        if isinstance(data, dict):
            yield data


def _import_cookie_guide(store: Store, account: str, settings: list[dict]) -> int:
    """Keep the first valid guide URL across the old configuration layers."""
    for data in settings:
        if url := _guide_url(data.get("cookieDoc")):
            with store.connection(True) as db:
                return db.execute(
                    "INSERT OR IGNORE INTO legacy_cookie_guides VALUES(?,?)",
                    (account, url),
                ).rowcount
    return 0


def _import_strategy_source(store: Store, account: str, settings: list[dict]) -> int:
    """Seed a robot's default guide source while preserving its existing choice."""
    for data in settings:
        value = data.get("defaultSource")
        if isinstance(value, str) and re.fullmatch(r"[1-7]", value.strip()):
            value = int(value)
        if type(value) is not int or not 1 <= value <= 7:
            continue
        with store.connection(True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS strategy_source(account TEXT PRIMARY KEY,source INTEGER)"
            )
            return db.execute(
                "INSERT OR IGNORE INTO strategy_source(account,source) VALUES(?,?)",
                (account, value),
            ).rowcount
    return 0


def group_settings(store: Store, account: str) -> dict[str, dict]:
    with store.connection() as db:
        return {
            row[0]: json.loads(row[1])
            for row in db.execute(
                "SELECT grp,settings FROM legacy_groups WHERE account=?", (account,)
            )
        }


def import_miao_settings(store: Store, path: Path) -> int:
    """Read literal settings written by Miao's CfgData.saveCfg."""
    from .admin import Admin, FIELDS, NUMBER_LIMITS, PROFILE_SERVER_CODE

    special = {
        "generic_help": "help",
        "abyss_summary": "uploadAbyssData",
        "theater_summary": "roleCombat",
        "hard_summary": "hardChallenge",
        "char_talent": "charWikiTalent",
    }
    names = {}
    for field in FIELDS:
        first, *rest = field.split("_")
        camel_case = first + "".join(word.title() for word in rest)
        names[special.get(field, camel_case)] = field
    rows = []
    for name, value in re.findall(
        r"^[ \t]*export[ \t]+const[ \t]+(\w+)[ \t]*=[ \t]*"
        r"""(true|false|[0-9]+|'[0-9]+'|"[0-9]+")[ \t]*;?[ \t]*(?://[^\n]*)?$""",
        path.read_text(encoding="utf-8-sig"),
        re.MULTILINE,
    ):
        field = names.get(name)
        if not field:
            continue
        if FIELDS[field].get("type") == "str":
            parsed = value.strip("'\"")
            if not re.fullmatch(PROFILE_SERVER_CODE, parsed):
                continue
        elif field in NUMBER_LIMITS and value.isdecimal():
            lower, upper = NUMBER_LIMITS[field]
            parsed = min(upper, max(lower, int(value)))
        elif field not in NUMBER_LIMITS and value in {"true", "false", "0", "1"}:
            parsed = value in {"true", "1"}
        else:
            continue
        rows.append((field, json.dumps(parsed)))
    Admin(store)
    with store.connection(True) as db:
        return db.executemany(
            "INSERT OR IGNORE INTO admin_options VALUES(?,?)", rows
        ).rowcount


def _import_group_layers(
    store: Store, account: str, root: Path, group: str | None
) -> int:
    import yaml

    layers = {}
    group_keys = {group, f"{account}:{group}"} if group is not None else None
    for file in ["config/config/group.yaml", "plugins/genshin/config/gacha.set.yaml"]:
        path = root / file
        if not path.is_file():
            continue
        for raw_key, raw in (
            yaml.safe_load(path.read_text(encoding="utf8")) or {}
        ).items():
            key = str(raw_key)
            if group_keys is not None and key not in group_keys:
                continue
            if not re.fullmatch(r"(?:\d+:)?(?:default|\d+)", key) or not isinstance(
                raw, dict
            ):
                continue
            values = layers.setdefault(key, {})
            values.update({k: v for k, v in raw.items() if k in GROUP_KEYS})
    with store.connection(True) as db:
        for key, values in layers.items():
            db.execute(
                "INSERT OR REPLACE INTO legacy_groups VALUES(?,?,?)",
                (account, key, json.dumps(values, ensure_ascii=False)),
            )
    return len(layers)


def _import_news_settings(
    store: Store, account: str, push: Path, group: str | None
) -> int:
    from datetime import datetime, timezone

    import yaml

    from .subscriptions import ensure_subscriptions, next_push, subscribe
    from .transport import Target

    scope = None if group is None else (account, group)
    ensure_subscriptions(store, group_scope=scope)
    raw = yaml.safe_load(push.read_text(encoding="utf8")) or {}
    if group is None:
        if raw.get("pushTime"):
            next_push(raw["pushTime"], datetime.now(timezone.utc))
        with store.connection(True) as db:
            db.execute(
                "INSERT OR REPLACE INTO news_settings VALUES(?,?)",
                (
                    account,
                    json.dumps(
                        {
                            k: raw[k]
                            for k in ("maxNum", "banWord", "pushTime")
                            if k in raw
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
    added = 0
    for game in ("gs", "sr", "zzz", "bbb", "bb", "wd"):
        for suffix, kind in (
            ("announceGroup", "公告"),
            ("infoGroup", "资讯"),
            ("ActivityPush", "到期活动"),
        ):
            mapping = raw.get(game + suffix) or {}
            for bot, groups in mapping.items():
                if str(bot) != account:
                    continue
                if group is not None and groups and not isinstance(groups, list):
                    raise ValueError("指定机器人的群订阅配置须为群号列表")
                for group_id in groups or []:
                    if group is not None and str(group_id) != group:
                        continue
                    target = Target("qq", account, account, str(group_id), "", "")
                    added += subscribe(store, target, game, kind, from_snapshot=True)
    return added


def import_settings(
    store: Store, account: str, root: Path, *, group: str | None = None
) -> dict[str, int]:
    """Import legacy settings, optionally limited to one group's own layers."""
    import yaml

    from .aliases import import_genshin_aliases, import_miao_aliases

    group_schema(store)
    total = {"群配置层": _import_group_layers(store, account, root, group)}
    if group is None:
        mys_settings = list(_mys_settings(root))
        total.update(
            {
                "Cookie教程新增": _import_cookie_guide(store, account, mys_settings),
                "默认攻略来源新增": _import_strategy_source(
                    store, account, mys_settings
                ),
                "喵喵别名新增": import_miao_aliases(store, account, root),
            }
        )
        miao_config = root / "plugins/miao-plugin/config/cfg.js"
        if miao_config.is_file():
            total["喵喵设置新增"] = import_miao_settings(store, miao_config)
        role_file = root / "plugins/genshin/config/role.name.yaml"
        if role_file.is_file():
            rows = yaml.safe_load(role_file.read_text(encoding="utf-8-sig"))
            total["角色别名新增"] = import_genshin_aliases(store, account, rows)
    push = root / "plugins/genshin/config/mys.pushNews.yaml"
    if push.is_file():
        total["推送订阅新增"] = _import_news_settings(store, account, push, group)
    return total
