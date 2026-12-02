"""Map HoYoLAB real-time notes to the fields consumed by the original cards."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from .hoyo import Vault
from .media import MiaoView


def duration(seconds: int, units: tuple[str, ...], *, zeros: bool = False) -> str:
    """Format the remaining time in the units used on a daily note."""
    parts = []
    for unit, divisor in zip(units, (86400, 3600, 60, 1)):
        count, seconds = divmod(seconds, divisor)
        if count or (zeros and parts):
            parts.append(f"{count}{unit}")
    return "".join(parts)


def clock(now: datetime, seconds: int) -> str:
    """Show the recovery time in the same local day as the displayed calendar."""
    if seconds <= 0:
        return ""
    end = now + timedelta(seconds=seconds)
    return ("明天 " if end.date() != now.date() else " ") + end.strftime("%H:%M")


def genshin_fields(note: Mapping[str, Any], now: datetime) -> dict:
    """Map resin, currency, expeditions, weekly bosses and transformer."""
    coin_seconds = int(note["home_coin_recovery_time"])
    expeditions = note.get("expeditions") or []
    transformer = note.get("transformer") or {}
    obtained = bool(transformer.get("obtained"))
    recovery = transformer.get("recovery_time") or {}
    return {
        "current_resin": note["current_resin"],
        "max_resin": note["max_resin"],
        "resinMaxTime": clock(now, int(note["resin_recovery_time"])),
        "current_home_coin": note["current_home_coin"],
        "max_home_coin": note["max_home_coin"],
        "coinTime": (
            duration(coin_seconds, ("天", "小时", "分钟"), zeros=True)
            if coin_seconds >= 86400
            else clock(now, coin_seconds).strip()
        ),
        "finished_task_num": note["finished_task_num"],
        "total_task_num": note["total_task_num"],
        "is_extra_task_reward_received": note["is_extra_task_reward_received"],
        "expeditions": expeditions,
        "current_expedition_num": note["current_expedition_num"],
        "max_expedition_num": note["max_expedition_num"],
        "remainedTime": clock(
            now,
            min(
                (int(expedition["remained_time"]) for expedition in expeditions),
                default=0,
            ),
        ),
        "remain_resin_discount_num": note["remain_resin_discount_num"],
        "resin_discount_num_limit": note["resin_discount_num_limit"],
        "transformer": {
            "obtained": obtained,
            "reached": obtained and bool(recovery.get("reached")),
            "recovery_time": "".join(
                f"{recovery[key]}{unit}"
                for key, unit in (("Day", "天"), ("Hour", "小时"), ("Minute", "分钟"))
                if obtained and int(recovery.get(key, 0)) > 0
            ),
        },
    }


def rail_fields(note: Any, now: datetime) -> dict:
    """Map Trailblaze Power and assignments to the original Star Rail layout."""
    seconds = int(note.stamina_recover_time.total_seconds())
    recovery = duration(seconds, ("天", "小时", "分钟", "秒"), zeros=True)
    # The pinned card formats the clock from the sub-day remainder and omits it
    # for a countdown made up only of minutes.
    if seconds > 0 and (seconds >= 3600 or seconds % 60):
        end = now + timedelta(seconds=seconds % 86400)
        recovery += (
            " | ["
            + ("今日" if end.date() == now.date() else "明日")
            + "]"
            + end.strftime("%H:%M")
        )
    expeditions = []
    for expedition in note.expeditions:
        remaining = int(expedition.remaining_time.total_seconds())
        expeditions.append(
            {
                "name": expedition.name,
                "avatars": list(expedition.avatars),
                "remaining_time": remaining,
                "dateTime": duration(remaining, ("天", "时", "分")),
                "bfTime": f"{(72000-remaining)/720:.4f}%",
            }
        )
    return {
        "current_stamina": note.current_stamina,
        "max_stamina": note.max_stamina,
        "bfStamina": f"{100 * note.current_stamina / max(1,note.max_stamina):.4f}%",
        "stamina_recover_time": seconds,
        "resinMaxTime": recovery,
        "accepted_epedition_num": note.accepted_expedition_num,
        "total_expedition_num": note.total_expedition_num,
        "expeditions": expeditions,
    }


def zzz_fields(note: dict, now: datetime) -> dict:
    """Map battery charge, engagement, scratch card and video store."""
    energy = note["energy"]
    fields = {
        "energy": {"progress": energy["progress"]},
        "vitality": note["vitality"],
        "card": "已完成" if "Done" in note["card_sign"] else "未完成",
        "sale_state": "正在营业" if "Doing" in note["vhs_sale"]["sale_state"] else "未营业",
    }
    seconds = int(energy["restore"])
    if seconds <= 0:
        return fields
    end = now + timedelta(seconds=seconds)
    period = next(
        name
        for hour, name in (
            (6, "凌晨"),
            (12, "上午"),
            (18, "下午"),
            (20, "傍晚"),
            (22, "晚上"),
            (24, "深夜"),
        )
        if end.hour < hour
    )
    fields.update(
        resinMaxTime=clock(now, seconds),
        resinMaxTimeMb2=period + end.strftime("%I:%M"),
        resinMaxTimeMb2Day="今天" if now.date() == end.date() else "明天",
    )
    return fields


async def note_view(vault: Vault, owner: str, game: str, uid: str) -> MiaoView:
    """Fetch one account's note and prepare the game's pinned template."""
    client = vault.client(owner, game, uid)
    now = datetime.now().astimezone()
    week = "星期" + "一二三四五六日"[now.weekday()]
    if game == "gs":
        note = await client.get_genshin_notes(int(uid), return_raw_data=True)
        data = genshin_fields(note, now)
        data["day"] = now.strftime("%m-%d %H:%M ") + week
    elif game == "sr":
        data = rail_fields(await client.get_starrail_notes(int(uid)), now)
        accounts = await client.get_game_accounts()
        account = next(
            (
                a
                for a in accounts
                if str(a.uid) == uid and a.game == client.default_game
            ),
            None,
        )
        data.update(
            day=week,
            nowDay=now.strftime("%Y年%m月%d日"),
            nickname=account.nickname if account else "",
            level=account.level if account else "",
        )
    else:
        data = zzz_fields(await client.get_zzz_notes(int(uid), return_raw_data=True), now)
        data["dayMb2"] = now.strftime("%Y年%m月%d日 %H:%M ") + week
    return MiaoView("note", {"game": game, "uid": uid, "data": {"uid": uid, **data}})
