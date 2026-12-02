"""Read the same public aggregate statistics as the pinned Miao plugin."""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from threading import Lock
from urllib.request import Request, build_opener

from .calendar import replace
from .character_card import resolve
from .gacha_link import DirectOnly
from .media import MiaoView
from .talent_refresh import refresh_talents

CONS = r"(?:喵喵)?角色(?:持有率?|命座|命之座|.命)(?:分布|统计|持有率?)?"
USE = r"(?:喵喵)?(?:深渊|幽境危战|幽境|危战)(?:第?.{1,2}层)?(?:角色)?(?:出场|使用)(?:率|统计)*"
TEAM = r"深渊(?:组队|配队|配对)"
PATTERN = f"(?:{CONS}|{USE}|{TEAM})"
URLS = {
    "cons": "https://api.lelaer.com/ys/getRoleAvg.php?star=all&lang=zh-Hans",
    "abyss": "https://api.yshelper.com/ys/getAbyssRank.php?star=all&role=all&lang=zh-Hans",
    "hard": "https://api.lelaer.com/ys/getAbyssRank2.php?star=all&role=all&lang=zh-Hans",
}


CACHE_LOCKS = {source: Lock() for source in URLS}


def _valid(data: object, source: str) -> bool:
    if not isinstance(data, dict):
        return False
    return isinstance(data.get("result"), (dict, list) if source == "cons" else list)


def _cached(cache: Path, source: str) -> tuple[dict, float] | None:
    try:
        stamp = cache.stat().st_mtime
        data = json.loads(cache.read_bytes())
    except (OSError, ValueError):
        return None
    return (data, time.time() - stamp) if _valid(data, source) else None


def get(directory: Path, source: str) -> dict:
    """Use a fresh public snapshot or retry its source before serving stale data."""
    cache = directory / (source + ".json")
    with CACHE_LOCKS[source]:
        cached = _cached(cache, source)
        if cached and cached[1] < 3600:
            return cached[0]
        try:
            with build_opener(DirectOnly()).open(
                Request(URLS[source], headers={"User-Agent": "Mozilla/5.0"}), timeout=12
            ) as response:
                raw = response.read(12 * 1024 * 1024 + 1)
            if len(raw) > 12 * 1024 * 1024:
                raise ValueError("统计响应超过限制")
            text = raw.decode("utf8")
            data, _ = json.JSONDecoder().raw_decode(text, text.index("{"))
            if not _valid(data, source):
                raise ValueError("统计服务未返回本期数据")
            directory.mkdir(parents=True, exist_ok=True)
            replace(cache, json.dumps(data, ensure_ascii=False).encode())
            return data
        except (OSError, ValueError, TypeError):
            if cached and cached[1] < 86400:
                return cached[0]
            raise ValueError("社区统计数据获取失败，请稍后重试~") from None


async def wiki_stats(service, name: str) -> dict:
    """Fetch public aggregate rows for one character; retain the offline wiki on failure."""
    folder = service.store.path.parent / "community-stats"
    average, abyss = await asyncio.gather(
        asyncio.to_thread(get, folder, "cons"),
        asyncio.to_thread(get, folder, "abyss"),
        return_exceptions=True,
    )
    if not isinstance(average, dict):
        return {}
    rows = average.get("result") or []
    if isinstance(rows, dict):
        rows = rows.values()
    character = resolve(name, "gs")
    if not character:
        return {}
    row = next(
        (
            item for item in reversed(list(rows))
            if isinstance(item, dict)
            and resolve(str(item.get("role", "")), "gs") == character
        ),
        None,
    )
    if not row:
        return {}
    owned = (
        next(
            (
                item.get("own_rate")
                for item in reversed(abyss.get("has_list") or [])
                if isinstance(item, dict)
                and resolve(str(item.get("name", "")), "gs") == character
            ),
            0,
        )
        if isinstance(abyss, dict)
        else 0
    )
    return {"average": row, "ownership": owned}


def _combat_talents(row: dict) -> bool:
    skills = row.get("talent") or {}
    return all(skills.get(slot) for slot in ("a", "e", "q"))


async def _team_roster(service, target, uid: str, fresh: dict) -> dict:
    """Reuse authorized roster skills and only request missing or stale talent data."""
    lock = service.roster_locks.setdefault((target.owner, "gs", uid), asyncio.Lock())
    async with lock:
        avatars = service.store.avatars("gs", uid)
        needs_detail = {}
        for char_id, row in fresh.items():
            prior = avatars.get(char_id, {})
            stamp = prior.get("_talent") or 0
            max_age = (48 if _combat_talents(prior) else 3) * 3600 * 1000
            if not _combat_talents(row) and time.time() * 1000 - stamp >= max_age:
                needs_detail[char_id] = row
        if needs_detail:
            try:
                await refresh_talents(
                    service.store,
                    service.vault.client(target.owner, "gs", uid),
                    "gs",
                    uid,
                    needs_detail,
                )
            except (OSError, ValueError):
                pass
            avatars = service.store.avatars("gs", uid)
        for char_id, row in fresh.items():
            prior = avatars.get(char_id, {})
            talents = {**(prior.get("talent") or {}), **(row.get("talent") or {})}
            avatars[char_id] = {**prior, **row, "talent": talents}
        return avatars


async def report(service, target, cmd: str) -> MiaoView | str:
    folder = service.store.path.parent / "community-stats"
    if re.fullmatch(CONS, cmd):
        avg, abyss = await asyncio.gather(
            asyncio.to_thread(get, folder, "cons"),
            asyncio.to_thread(get, folder, "abyss"),
            return_exceptions=True,
        )
        if not isinstance(avg, dict):
            return "角色持有数据获取失败，请稍后重试~"
        return MiaoView(
            "communityCons",
            {"cmd": cmd, "avg": avg, "abyss": abyss if isinstance(abyss, dict) else {}},
        )
    if re.fullmatch(TEAM, cmd):
        owned = service.vault.uids(target.owner, "gs")
        uids = service.store.bindings(target.owner, "gs") or owned
        if not uids or uids[0] not in owned:
            return f"请绑定ck后再使用#{cmd}"
        uid = uids[0]
        fresh, abyss = await asyncio.gather(
            service.recent_roster(target, "gs", uid, 120),
            asyncio.to_thread(get, folder, "abyss"),
            return_exceptions=True,
        )
        if not isinstance(abyss, dict) or not isinstance(abyss.get("has_list"), list):
            return "深渊组队数据获取失败，请稍后重试~"
        avatars = await _team_roster(
            service, target, uid, fresh if isinstance(fresh, dict) else {}
        )
        if not avatars:
            return "暂无角色数据，请先 #米游社更新面板 或 #更新面板"
        return MiaoView(
            "communityTeam",
            {"cmd": cmd, "uid": uid, "avatars": avatars, "abyss": abyss},
        )
    hard = bool(re.search("幽境|危战", cmd))
    try:
        abyss = await asyncio.to_thread(get, folder, "hard" if hard else "abyss")
    except ValueError:
        prefix = "幽境危战" if hard else "深渊"
        return f"{prefix}使用率数据获取失败，请稍后重试~"
    return MiaoView("communityUsage", {"cmd": cmd, "abyss": abyss})
