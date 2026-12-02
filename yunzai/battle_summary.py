"""喵喵个人深渊、剧诗与幽境战绩。"""

from __future__ import annotations

import html
import re
from dataclasses import replace

from .media import MiaoView
from .news import pictures
from .public_queries import PublicQuotaError

ABYSS = r"(?:喵喵|上传|本期)*(?:深渊|深境螺旋|深境)"
THEATER = r"(?:喵喵)*(?:本期|上期)?(?:幻想真境剧诗|幻想|幻境|剧诗)"
HARD = (
    r"(?:喵喵)*(?:本期|上期)?(?:幽境危战|幽境|危战)(?:单人|单挑|组队|多人|合作|最佳)?"
)
SUFFIX = r"[ |0-9]*(?:数据)?"
PATTERN = rf"(?:{ABYSS}|{THEATER}|{HARD}){SUFFIX}"
EXPLICIT = re.compile(
    r"#(?:(?:喵喵|上传)深渊|喵喵(?:本期|上期)?(?:幻想真境剧诗|幻想|幻境|剧诗|"
    r"(?:幽境危战|幽境|危战)(?:单人|单挑|组队|多人|合作|最佳)?))(?:数据)?"
)
UID = re.compile(r"(?<![0-9])(?:18[0-9]{8}|[1-9][0-9]{8})(?![0-9])")


def option(cmd: str) -> str:
    if "深" in cmd:
        return "abyss_summary"
    if "幽" in cmd or "危战" in cmd:
        return "hard_summary"
    return "theater_summary"


def enabled(game: str, cmd: str, raw: str, configured: bool) -> bool:
    """Match the registered entry and the fixed handler's explicit override."""
    return game == "gs" and bool(
        re.fullmatch(PATTERN, cmd) and (configured or EXPLICIT.fullmatch(raw))
    )


def icons(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "icon" and isinstance(item, str):
                yield item
            elif isinstance(item, (list, dict)):
                yield from icons(item)
    elif isinstance(value, list):
        for item in value:
            yield from icons(item)


async def report(
    service,
    target,
    cmd: str,
    *,
    raw: str = "",
    mentioned_user: str = "",
    sender_card: str = "",
):
    from genshin import utility

    field = option(cmd)
    raw = raw or "#" + cmd
    explicit = bool(EXPLICIT.fullmatch(raw))
    requested = UID.search(cmd)
    abyss = field == "abyss_summary"
    lookup = (
        replace(target, data_user=mentioned_user)
        if abyss and mentioned_user
        else target
    )
    try:
        uid = (
            requested[0]
            if abyss and requested and not mentioned_user
            else service.required_uid(lookup, "gs")
        )
    except ValueError:
        card_uid = (
            UID.search(sender_card)
            if abyss and target.group and not mentioned_user
            else None
        )
        if not card_uid:
            return f"请绑定ck后再使用{raw}" if explicit else None
        uid = card_uid[0]
    own = True
    try:
        client = service.vault.client(target.owner, "gs", uid)
    except ValueError:
        if not abyss:
            return f"请绑定ck后再使用{raw}" if explicit else None
        try:
            client = service.public_queries.client(target, uid)
        except PublicQuotaError as error:
            return str(error)
        except ValueError:
            return f"请绑定ck后再使用{raw}" if explicit else None
        own = False
    previous = "上期" in cmd
    period = "上期" if previous else "本期"
    popularity = []
    if abyss:
        record = await client.get_genshin_spiral_abyss(
            int(uid), previous=False, raw=True
        )
        floors = record.get("floors") or []
        first = (floors[0].get("levels") or []) if floors else []
        battles = first[0].get("battles") if first else None
        if battles is None:
            return "暂未获得本期深渊挑战数据..."
        if not battles and not own:
            return f"请绑定ck后再使用{raw}" if explicit else None
        mode = "miaoAbyss"
    elif field == "theater_summary":
        seasons = (
            await client.get_imaginarium_theater(int(uid), need_detail=True, raw=True)
        ).get("data", [])
        if len(seasons) <= previous or seasons[previous].get("has_detail_data") in (
            None,
            False,
            "false",
        ):
            return f"暂未获得{period}幻想真境剧诗挑战数据..."
        record = seasons[previous]
        mode = "miaoTheater"
    else:
        seasons = await client.get_stygian_onslaught(int(uid), raw=True)
        if len(seasons) <= previous:
            return f"暂未获得{period}幽境危战挑战数据..."
        record = dict(seasons[previous])
        keys = (
            ("single",)
            if re.search("单人|单挑", cmd)
            else ("mp",) if re.search("组队|多人|合作", cmd) else ("single", "mp")
        )
        records = [
            record[k]
            for k in keys
            if (record.get(k) or {}).get("has_data") and record[k].get("best")
        ]
        if not records:
            return f"暂未获得{period}幽境危战挑战数据..."
        record["best"] = max(
            records, key=lambda r: r["best"]["difficulty"] * 1000 - r["best"]["second"]
        )
        for fight in record["best"].get("challenge", []):
            monster = fight.get("monster") or {}
            monster["desc"] = [
                re.sub(
                    r"&lt;(/?color(?:=#[0-9a-fA-F]{6,8})?)&gt;",
                    r"<\1>",
                    html.escape(line),
                )
                for line in monster.get("desc", [])
            ]
        popularity = (
            await client.request_game_record(
                "hard_challenge/popularity",
                game=client.default_game,
                params={
                    "role_id": int(uid),
                    "server": utility.recognize_genshin_server(int(uid)),
                },
            )
        ).get("avatar_list", [])
        mode = "miaoHard"
    if own:
        details = await client.get_genshin_detailed_characters(
            int(uid), return_raw_data=True
        )
        if len(details.get("list") or []) <= 3:
            return "角色信息获取失败"
        avatars = await service.calc("normalizeMys", game="gs", payload=details)
        if not avatars:
            return "角色信息获取失败"
        avatars = service.store.merge_battle_avatars(uid, avatars)
    else:
        details = await client.request_game_record(
            "character/list",
            game=client.default_game,
            method="POST",
            data={
                "role_id": int(uid),
                "server": utility.recognize_genshin_server(int(uid)),
            },
        )
        rows = details.get("list") or details.get("avatars") or []
        if len(rows) <= 3:
            return "角色信息获取失败"
        avatars = {
            str(row["id"]): {
                "id": row["id"],
                "level": row.get("level"),
                "elem": row.get("element"),
                "cons": row.get("actived_constellation_num"),
                "fetter": row.get("fetter"),
                "weapon": (
                    {
                        "name": row["weapon"].get("name"),
                        "level": row["weapon"].get("level"),
                        "promote": row["weapon"].get("promote_level"),
                        "affix": row["weapon"].get("affix_level"),
                    }
                    if row.get("weapon")
                    else {}
                ),
                "_source": "mys",
            }
            for row in rows
            if row.get("id")
        }
    return MiaoView(
        mode,
        {
            "game": "gs",
            "uid": uid,
            "record": record,
            "avatars": avatars,
            "popularity": popularity,
            "newsImages": await pictures(
                service.store.path.parent / "game-icons", set(icons(record))
            ),
        },
    )
