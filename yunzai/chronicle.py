"""Account-bound game records exposed through explicit chat commands."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace

from . import abyss_stats, battle_summary, calculator, tarot, tcg
from .public_queries import VISIBLE
from .exchange import PATTERN as CODE_PATTERN, REDEEM, codes, redeem
from .news import pictures
from .media import MiaoView
from .game import Game
from .hoyo import query_security_message
from .transport import Target
from .store import CARD_UID

PATTERN = r"^[#*/%](?:原神|星铁|绝区零)?(?:(?:本期|上期|往期)?(?:深渊|深境|深境螺旋)(?:本期|上期|往期)?(?:第?(?:\d{1,2}|十二|十一|十|九)层)?|(?:本期|上期)?(?:幻想真境剧诗|幻想|剧诗|幽境危战|幽境|危战)|月谕圣牌(?:收藏)?|角色(?:卡片)?|角色3|(?:四星|五星|4星|5星)?武器|宝箱|成就|尘歌壶|家园|探索|探险|声望|探险度|探索度|邦布|人偶|七圣(?:召唤)?查询(?:角色|行动)?(?:卡)?牌(?:列表)?)$"
PATTERN += rf"|^[#*/%](?:原神|星铁|绝区零)?{REDEEM}$|^[#*]?{CODE_PATTERN}$"


PATTERN += r"|^#?" + tarot.PATTERN + "$|^#" + abyss_stats.PATTERN + "$"

PATTERN += r"|^#*" + battle_summary.PATTERN + "$"
PATTERN += r"|^#*" + tcg.PATTERN + "$|^[#*]?(?:原神|星铁)?" + calculator.PATTERN + "$"

BLUEPRINT = r"尘歌壶(?:模数(?:养成|计算|养成计算)|(?:模数|养成|养成计算)\d{10,15})"
PATTERN += r"|^#?" + BLUEPRINT + r"$|^#*(?:角色3|角色卡片)$|^角色$"

ROLE_ABYSS = r"(?:本期|上期|往期)?(?:深渊|深境螺旋|深境)(?:本期|上期|往期)?"
ROLE_FLOOR = r"第?(?:9|10|11|12|九|十|十一|十二)层"
ROLE_UID_VALUE = r"18[0-9]{8}|[1-9][0-9]{8}"
ROLE_RECORD = (
    rf"(?:{ROLE_ABYSS}(?:{ROLE_FLOOR})?"
    r"|(?:[四五45]星)?武器"
    r"|宝箱|成就|尘歌壶|家园|探索|探险|声望|探索度|探险度"
    r")"
)
ROLE_UID = rf"(?P<command>{ROLE_RECORD})[ \t]*(?P<uid>{ROLE_UID_VALUE})"
PATTERN += (
    rf"|^#(?:原神)?{ROLE_UID}$"
    rf"|^#*{ROLE_ABYSS}{ROLE_FLOOR}(?:[ \t]*(?:{ROLE_UID_VALUE}))?$"
)


def explicit_role_query(cmd: str) -> tuple[str, str] | None:
    """Extract a whole UID from the fixed genshin read-only role commands."""
    match = re.fullmatch(ROLE_UID, cmd)
    return (match["command"], match["uid"]) if match else None


def public_role_command(game: str, cmd: str, use_summary: bool = False) -> bool:
    """Identify the fixed genshin commands that use its public UID selector."""
    if game != "gs" or (use_summary and re.fullmatch(battle_summary.PATTERN, cmd)):
        return False
    return bool(
        explicit_role_query(cmd)
        or re.fullmatch(rf"{ROLE_RECORD}|角色(?:卡片|3)?", cmd)
    )


def ordinary_battle_command(game: str, cmd: str) -> bool:
    return bool(
        re.fullmatch(
            r"(?:本期|上期)?(?:深渊|深境|深境螺旋|幻想真境剧诗|幻想|剧诗)", cmd
        )
        or (game == "gs" and explicit_role_query(cmd) is not None)
    )


def _current_role_uid(service: Game, owner: str, game: str) -> str:
    uids = service.store.bindings(owner, game) or service.store.numbered_bindings(owner, game)
    return uids[0] if uids else ""


async def chronicle(
    service: Game,
    target: Target,
    game: str,
    cmd: str,
    sender: str = "",
    use_summary: bool = False,
    *,
    mentioned_user: str = "",
    sender_card: str = "",
    summary_raw: str | None = None,
    summary_fallback: bool = True,
):
    raw = summary_raw if summary_raw is not None else "#" + cmd
    if re.fullmatch(battle_summary.PATTERN, cmd):
        if battle_summary.enabled(game, cmd, raw, use_summary):
            report = await battle_summary.report(
                service,
                target,
                cmd,
                raw=raw,
                mentioned_user=mentioned_user,
                sender_card=sender_card,
            )
            if report is not None:
                return report
            if not summary_fallback:
                return None
            use_summary = False
        if not ordinary_battle_command(game, cmd):
            return None
    if re.fullmatch(abyss_stats.PATTERN, cmd):
        return await abyss_stats.report(service, target, cmd)
    if re.fullmatch(CODE_PATTERN, cmd):
        return await asyncio.to_thread(codes, game, cmd)
    if match := re.fullmatch(REDEEM, cmd):
        sender_target = replace(target, data_user="")
        uid = service.required_uid(sender_target, game)
        return await asyncio.to_thread(
            redeem, service.vault, sender_target.owner, game, uid, match[1]
        )
    if re.fullmatch(BLUEPRINT, cmd):
        code = re.search(r"\d{10,15}$", cmd)
        if not code:
            return "尘歌壶模数养成计算\n指令：#尘歌壶模数 加上10至15位模数ID"
        from genshin import utility

        uid = service.required_uid(target, "gs")
        client = service.vault.client(target.owner, "gs", uid)
        blueprint = await client.request_calculator(
            "furniture/blueprint",
            method="GET",
            params={
                "share_code": code[0],
                "region": utility.recognize_genshin_server(int(uid)),
            },
        )
        items = blueprint.get("list") or []
        if not items:
            return "未查到该尘歌壶模数，请检查模数和服务器"
        required = await client.request_calculator(
            "furniture/compute",
            data={
                "list": [
                    {"id": int(item["id"]), "cnt": int(item["num"])} for item in items
                ]
            },
        )
        materials = required.get("list") or []
        refs = {r.get("icon_url", "") for r in items} | {
            m.get("icon", "") for m in materials
        }
        return MiaoView(
            "blueprint",
            {
                "game": "gs",
                "data": {
                    "uid": uid,
                    "share_code": code[0],
                    "blueprint": {"data": {"list": items}},
                    "computes": materials,
                },
                "newsImages": await pictures(
                    service.store.path.parent / "game-icons", refs
                ),
            },
        )
    if re.fullmatch(calculator.PATTERN, cmd):
        return await calculator.report(service, target, game, cmd)
    public_role = public_role_command(game, cmd, use_summary)
    explicit = explicit_role_query(cmd) if public_role else None
    explicit_uid = ""
    if explicit:
        cmd, explicit_uid = explicit
    if public_role:
        uid = ""
        if target.group and mentioned_user:
            mentioned_owner = replace(target, data_user=mentioned_user).owner
            uid = _current_role_uid(service, mentioned_owner, game)
            if not uid:
                return "尚未绑定uid"
        else:
            uid = explicit_uid or _current_role_uid(service, target.owner, game)
            discovered = explicit_uid
            if not uid and target.group and (match := CARD_UID.search(sender_card)):
                discovered = uid = match[0]
            if discovered:
                sender_owner = replace(target, data_user="").owner
                service.store.bind_if_unset(sender_owner, game, discovered)
            if not uid:
                uid = service.required_uid(target, game)
    else:
        uid = service.required_uid(target, game)
    client = (
        service.public_queries.client(target, uid)
        if game == "gs"
        and re.fullmatch(VISIBLE, cmd)
        and not cmd.endswith(("剧诗", "幻想"))
        else service.vault.client(target.owner, game, uid)
    )
    if game == "zzz" and cmd in ("邦布", "人偶"):
        items = await client.get_bangboos(int(uid))
        rows = [
            {
                "name": v.name,
                "level": v.level,
                "rarity": v.rarity,
                "star": v.star,
                "icon": str(v.icon),
            }
            for v in items
        ]
        if not rows:
            return "暂无已拥有的邦布"
        return MiaoView(
            "bangboo",
            {
                "game": "zzz",
                "data": {"uid": uid, "list": rows},
                "newsImages": await pictures(
                    service.store.path.parent / "game-icons", {v["icon"] for v in rows}
                ),
            },
        )
    if game != "gs":
        return None
    from genshin import utility

    params = {"role_id": int(uid), "server": utility.recognize_genshin_server(int(uid))}
    if "深" in cmd:
        report = await client.get_genshin_spiral_abyss(
            int(uid), previous=bool(re.search("上期|往期", cmd)), raw=True
        )
        floor = re.search(r"(\d+|十二|十一|十|九)层", cmd)
        if floor:
            number = (
                int(floor[1])
                if floor[1].isdigit()
                else {"九": 9, "十": 10, "十一": 11, "十二": 12}[floor[1]]
            )
            row = next(
                (v for v in reversed(report.get("floors") or []) if str(v.get("index")) == str(number)),
                None,
            )
            if not row:
                return f"uid:{uid}，暂无第{number}层数据"
            index = await client.request_game_record(
                "index", game=client.default_game, params=params
            )
            return MiaoView(
                "abyssFloor",
                {
                    "game": "gs",
                    "uid": uid,
                    "data": {
                        "uid": uid,
                        "floorIndex": number,
                        "floor": row,
                        "index": index,
                    },
                },
            )
        if int(report.get("total_battle_times") or 0) <= 0:
            return f"uid{uid}，暂无挑战数据。"
        if not report.get("damage_rank"):
            return f"uid{uid}，数据还没更新，请稍后再试"
        return MiaoView(
            "abyssOverview",
            {
                "game": "gs",
                "uid": uid,
                "data": {"uid": uid, "name": sender, "report": report},
            },
        )
    if re.fullmatch(tarot.PATTERN, cmd):
        return await tarot.report(service.store, target, client, uid, sender, cmd)
    if cmd.endswith(("剧诗", "幻想")):
        raw = await client.get_imaginarium_theater(int(uid), raw=True)
        seasons = raw.get("data") or []
        which = 1 if cmd.startswith("上期") else 0
        pending = f"uid{uid}，幻想真境剧诗数据还没更新，请稍后再试"
        if which == 0 and raw.get("has_detail_data") in (False, "false"):
            return pending
        if len(seasons) <= which:
            return "该期暂无挑战记录"
        season = seasons[which]
        if not season.get("has_data") or season.get("has_data") == "false":
            return "该期暂无挑战记录"
        if season.get("has_detail_data") in (False, "false"):
            return pending
        if not season.get("detail"):
            return "该期暂无挑战记录"
        index = await client.request_game_record(
            "index", game=client.default_game, params=params
        )
        role = dict(index.get("role") or {})
        primary = role.get("game_head_icon") or ""
        fallback = role.get("AvatarUrl") or ""
        refs = {primary, fallback}
        for room in season["detail"].get("rounds_data") or []:
            for kind in ("buffs", "choice_cards"):
                refs.update(row.get("icon", "") for row in room.get(kind) or [])
        images = await pictures(service.store.path.parent / "game-icons", refs)
        if primary not in images and fallback in images:
            role.pop("game_head_icon", None)
        return MiaoView(
            "theaterCombat",
            {
                "game": "gs",
                "uid": uid,
                "data": {
                    "uid": uid,
                    "role": role,
                    "detail": season["detail"],
                    "stat": season["stat"],
                    "schedule": season.get("schedule"),
                },
                "newsImages": images,
            },
        )
    if re.fullmatch(tcg.PATTERN, cmd):
        return await tcg.report(
            client, uid, cmd, service.store.path.parent / "game-icons"
        )
    if "武器" in cmd:
        raw = await client.request_game_record(
            "character/list", game=client.default_game, method="POST", data=params
        )
        avatars = raw.get("list") or raw.get("avatars") or []
        if not avatars:
            return "暂无对应武器记录"
        # Star prefixes are aliases of the original equipped weapon page.
        avatars = [
            avatar
            for avatar in avatars
            if avatar.get("weapon") and int(avatar["weapon"]["rarity"]) > 1
        ]
        return MiaoView(
            "weaponList", {"uid": uid, "game": "gs", "data": {"avatars": avatars}}
        )
    card = cmd in {"角色", "角色卡片", "角色3"}
    try:
        index = await client.request_game_record(
            "index",
            game=client.default_game,
            params=params if card else {**params, "avatar_list_type": 0},
        )
    except Exception as error:
        if card and (hint := query_security_message(error)):
            return hint
        raise
    if not index.get("stats"):
        return "暂无角色战绩，请检查数据公开设置"
    tcg_stats = {}
    if not card:
        try:
            tcg_stats = await client.request_game_record(
                "gcg/basicInfo", game=client.default_game, params=params
            )
        except Exception:
            pass
    return MiaoView(
        "roleCard" if card else "roleExplore",
        {
            "game": "gs",
            "uid": uid,
            "user": target.user,
            "sender": sender,
            "data": {"index": index, "basicInfo": tcg_stats},
        },
    )
