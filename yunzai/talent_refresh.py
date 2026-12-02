"""Refresh combat talents from the owner's HoYoLAB calculator."""

from __future__ import annotations

import asyncio
import logging
import time

from genshin import utility

from .store import Store


def talent_levels(game: str, detail: dict) -> dict[str, int]:
    if game == "gs":
        skills = [
            row
            for row in detail.get("skill_list") or []
            if isinstance(row, dict)
            and type(row.get("id")) is int
            and type(row.get("max_level")) is int
            and row["max_level"] >= 10
            and type(row.get("level_current")) is int
            and row["level_current"] > 0
        ]
        skills.sort(key=lambda row: row["id"])
        if len(skills) < 3:
            return {}
        return {key: row["level_current"] for key, row in zip("aeq", skills)}
    skills = [
        row
        for row in detail.get("skills") or []
        if isinstance(row, dict)
        and isinstance(row.get("anchor"), str)
        and type(row.get("cur_level")) is int
        and row["cur_level"] > 0
    ]
    skills.sort(key=lambda row: str(row.get("point_id", "")))
    return {
        key: row["cur_level"]
        for row in skills
        for index, key in enumerate("aeqt", start=1)
        if f"Point0{index}" in row["anchor"]
    }


async def _owned_detail(client, game: str, uid: str, role_id: int) -> dict:
    if game == "gs":
        return await client.request_calculator(
            "sync/avatar/detail",
            method="GET",
            params={
                "uid": uid,
                "region": utility.recognize_genshin_server(int(uid)),
                "avatar_id": role_id,
            },
        )
    base = (
        "https://api-takumi.mihoyo.com/"
        if client.region.value == "cn"
        else "https://sg-public-api.hoyolab.com/"
    )
    return await client.request(
        base + "event/rpgcalc/avatar/detail",
        method="GET",
        params={
            "game": "hkrpg",
            "lang": "zh-cn",
            "item_id": role_id,
            "tab_from": "TabOwned",
            "change_target_level": 0,
            "uid": uid,
            "region": utility.recognize_starrail_server(int(uid)),
        },
    )


async def refresh_talents(
    store: Store, client, game: str, uid: str, avatars: dict
) -> int:
    """Save only roles with new authorized combat talent levels."""
    limit = asyncio.Semaphore(5)
    failures = 0

    async def fetch(role_id: str) -> dict[str, int]:
        nonlocal failures
        async with limit:
            if failures > 5:
                return {}
            try:
                detail = await _owned_detail(client, game, uid, int(role_id))
                levels = talent_levels(game, detail)
            except Exception as error:
                logging.getLogger(__name__).warning(
                    "角色天赋读取失败 %s", type(error).__name__
                )
                levels = {}
            if not levels:
                failures += 1
            return levels

    role_ids = list(avatars)
    results = await asyncio.gather(*(fetch(role_id) for role_id in role_ids))
    timestamp = time.time_ns() // 1_000_000
    updates = {}
    for role_id, levels in zip(role_ids, results):
        if not levels:
            continue
        updates[role_id] = {
            **avatars[role_id],
            "talent": levels,
            "_talent": timestamp,
        }
    if updates:
        store.save_avatars(game, uid, updates, talents_only=True)
    return len(updates)
