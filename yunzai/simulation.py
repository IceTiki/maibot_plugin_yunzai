"""Persistent simulated wish pools, pity counters and the daily four o'clock reset."""

from __future__ import annotations

import json
import random
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from .community import CN
from .media import MiaoView
from .store import Store
from .transport import Target

PATTERN = (
    r"^(?:#*(?:10|[武器池常驻]*十+|抽|单)[连抽卡奖][123武器池常驻]*"
    r"|#*定轨|#定轨[^\r\n\u2028\u2029]*)$"
)
DATA = json.loads(
    (Path(__file__).with_name("simulation.json")).read_text(encoding="utf-8")
)


RETENTION = 14 * 86400


def schema(db: sqlite3.Connection) -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS simulations(owner TEXT,chat TEXT,data TEXT,PRIMARY KEY(owner,chat))"
    )


def import_sessions(store: Store, account: str, snapshot: dict) -> int:
    """Import unexpired original counters without overwriting subsequent local draws."""
    if snapshot.get("version") != 1 or not isinstance(snapshot.get("sessions"), list):
        raise ValueError("不支持的模拟十连快照格式")
    now = int(datetime.now(CN).timestamp())
    added = 0
    with store.connection(True) as db:
        schema(db)
        for item in snapshot["sessions"]:
            user, chat = item["user"], item["chat"]
            if not re.fullmatch(r"[0-9]+", user) or not re.fullmatch(
                r"private|[0-9]+", chat
            ):
                raise ValueError("模拟十连快照的会话格式异常")
            expires = int(item["expires"])
            if expires <= now:
                continue
            raw = item["state"]
            today, week = raw["today"], raw["week"]
            state = {
                "last": expires - RETENTION,
                "day_expires": int(today["expire"]),
                "week_expires": int(week["expire"]),
                "draws": int(today["num"]) + int(today["weaponNum"]),
                "weapon_draws": int(today["weaponNum"]),
                "stars": today["star"],
                "fives": int(week["num"]),
            }
            for bucket in ("role", "permanent", "weapon"):
                data = raw[bucket]
                state[bucket] = {
                    "pity": int(data["num5"]),
                    "pity4": int(data["num4"]),
                    "up5": bool(int(data["isUp5"])),
                    "up4": bool(int(data["isUp4"])),
                    "path": int(data["type"]) - 1 if bucket == "weapon" else 0,
                    "fate": int(data["lifeNum"]) if bucket == "weapon" else 0,
                }
            identity = Target("qq", account, user, "", "", "").owner
            added += db.execute(
                "INSERT OR IGNORE INTO simulations(owner,chat,data) VALUES(?,?,?)",
                (identity, chat, json.dumps(state, ensure_ascii=False)),
            ).rowcount
    return added


def probability(pity: int, weapon: bool, weekly: int) -> int:
    if weapon:
        base = 70 * (3 if weekly == 1 else 1)
        if pity >= 80:
            return 10000
        if pity >= 62:
            return base + (pity - 61) * 700
        if pity >= 45:
            return base + (pity - 45) * 60
        return base + (pity - 10) * 30 if 10 <= pity <= 20 else base
    if pity >= 90:
        return 10000
    if pity >= 74:
        return 590 + (pity - 74) * 530
    if pity >= 60:
        return 60 + (pity - 50) * 40
    return 60 * (2 if weekly == 1 else 1)


def draw_one(
    bucket: str,
    pool: dict,
    state: dict,
    five: list[str],
    four: list[str],
    index: int,
    *,
    first_banner: list[str] | None = None,
) -> dict:
    """Resolve one wish with the pinned rates, pity, guarantees and weapon path."""
    general = DATA["defaults"]
    weapon = bucket == "weapon"
    permanent = bucket == "permanent"
    path = pool["path"]
    chosen = five[path] if weapon and path in (0, 1) else ""
    result = {"index": index, "isBigUP": False, "isBing": False, "have": False}
    if random.randint(1, 10000) <= probability(pool["pity"], weapon, state["fives"]):
        rank = 5
        n = pool["pity"] + 1
        result["num"] = n
        pool["pity"] = 0
        pool["pity4"] += 1
        item_type = "weapon" if weapon else "role"
        if weapon and chosen and pool["fate"] >= 2:
            name = chosen
            result["isBing"] = True
        elif random.randint(1, 100) <= (0 if permanent else 101 if pool["up5"] else 50):
            result["isBigUP"] = bool(pool["up5"])
            pool["up5"] = False
            name = random.choice(five)
        else:
            if permanent:
                item_type = "role" if random.randint(1, 100) <= 50 else "weapon"
            else:
                pool["up5"] = True
            excluded = first_banner if bucket == "role" and first_banner else five
            name = random.choice(
                [
                    item
                    for item in general[item_type + "5"]
                    if permanent or item not in excluded
                ]
            )
        if weapon:
            pool["fate"] = 0 if not chosen or name == chosen else pool["fate"] + 1
        state["stars"].append({"name": name, "num": n})
        state["fives"] += 1
        result["rand"] = random.randint(1, 7)
    else:
        pool["pity"] += 1
        pity4 = pool["pity4"]
        rate = 10000 if pity4 >= 9 else 510 + max(0, pity4 - 4) ** 2 * 500
        if random.randint(1, 10000) <= rate:
            rank = 4
            pool["pity4"] = 0
            threshold = 0 if permanent else 100 if pool["up4"] else 75 if weapon else 50
            if random.randint(1, 100) <= threshold:
                name = random.choice(four)
                item_type = "weapon" if weapon else "role"
                pool["up4"] = False
            else:
                item_type = "role" if random.randint(1, 100) <= 50 else "weapon"
                name = random.choice(
                    [n for n in general[item_type + "4"] if permanent or n not in four]
                )
                pool["up4"] = True
        else:
            rank = 3
            pool["pity4"] += 1
            item_type = "weapon"
            name = random.choice(general["weapon3"])
    result.update(
        name=name, type=item_type, star=rank, element=DATA["elements"].get(name, "")
    )
    return result


def simulate(
    store: Store,
    target: Target,
    cmd: str,
    admin: bool,
    limit: int,
    display_name: str = "",
    separate: bool = False,
    *,
    quota_name: str | None = None,
):
    """Persist the ten-draw result and the four o'clock quota in one transaction."""
    path_command = cmd.startswith("定轨")
    if path_command:
        bucket = "weapon"
    elif "常驻" in cmd:
        bucket = "permanent"
    else:
        bucket = "weapon" if "武器" in cmd else "role"
    now = datetime.now(CN)
    day = (now - timedelta(hours=4)).date().isoformat()
    week = (now.date() - timedelta(days=now.weekday())).isoformat()
    featured = next(
        (
            p
            for p in reversed(DATA["pools"])
            if now.replace(tzinfo=None) <= datetime.fromisoformat(p["endTime"])
        ),
        DATA["pools"][0],
    )
    context = target.group or "private"
    with store.connection(True) as db:
        schema(db)
        row = db.execute(
            "SELECT data FROM simulations WHERE owner=? AND chat=?",
            (target.owner, context),
        ).fetchone()
        state = json.loads(row[0]) if row else {}
        if state.get("last", now.timestamp()) < now.timestamp() - RETENTION:
            state = {}
        instant = int(now.timestamp())
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if "day_expires" in state:
            if instant <= state["day_expires"]:
                state["day"] = day
            else:
                state.pop("day", None)
        if "week_expires" in state:
            if instant <= state["week_expires"]:
                state["week"] = week
            else:
                state.pop("week", None)
        if state.get("day") != day:
            state.update(day=day, draws=0, weapon_draws=0, stars=[])
        state.setdefault("weapon_draws", 0)
        state.setdefault("stars", [])
        if state.get("week") != week:
            state.update(week=week, fives=0)
            days_to_sunday = 7 - (now.isoweekday() % 7)
            state["week_expires"] = (
                int((midnight + timedelta(days=days_to_sunday + 1)).timestamp()) - 1
            )
        default_pool = {
            "pity": 0,
            "pity4": 0,
            "up5": False,
            "up4": False,
            "path": 0,
            "fate": 0,
        }
        if not any(k in state for k in ("role", "permanent", "weapon")):
            # The initial upstream record shares both character counters until its first save.
            state.update(
                role=default_pool, permanent=default_pool, weapon=default_pool.copy()
            )
        pool = state.setdefault(bucket, default_pool.copy())
        five = featured[
            "weapon5" if bucket == "weapon" else "up5_2" if "2" in cmd else "up5"
        ]
        four = featured["weapon4" if bucket == "weapon" else "up4"]
        if path_command:
            index = (pool["path"] + 2) % 3 - 1
            pool.update(path=index, fate=0)
            result = (
                "定轨成功\n"
                + "\n".join(
                    ("[√] " if i == index else "[  ] ") + n for i, n in enumerate(five)
                )
                if index >= 0
                else "\n定轨已取消"
            )
        else:
            weapon_draws = state["weapon_draws"]
            bucket_draws = (
                weapon_draws if bucket == "weapon" else state["draws"] - weapon_draws
            )
            daily = bucket_draws if separate else state["draws"]
            if not admin and daily >= limit * 10:
                stars = state["stars"]
                text = (
                    (
                        "今日五星："
                        + (
                            f"{len(stars)}个"
                            if len(stars) >= 4
                            else "\n".join(f"{s['name']}({s['num']})" for s in stars)
                        )
                    )
                    if stars
                    else f"今日已抽，累计{bucket_draws}抽无五星"
                )
                if stars and state["fives"] >= 2:
                    text += f"\n本周：{state['fives']}个五星"
                name = display_name if quota_name is None else quota_name
                short_name = name if len(name) <= 8 else name[:5] + "..."
                return short_name + "\n" + text
            rows = [
                draw_one(
                    bucket, pool, state, five, four, i, first_banner=featured["up5"]
                )
                for i in range(1, 11)
            ]
            seen = set()
            for row in rows:
                row["have"] = row["star"] >= 4 and row["name"] in seen
                seen.add(row["name"])
            rows.sort(
                key=lambda row: (-row["star"], row["type"], row["have"], row["index"])
            )
            state["draws"] += 10
            if bucket == "weapon":
                state["weapon_draws"] += 10
            result = MiaoView(
                "simulation",
                {
                    "game": "gs",
                    "data": {
                        "list": rows,
                        "name": display_name or target.user,
                        "info": f"累计「{pool['pity']}抽」",
                        "nowFive": sum(r["star"] == 5 for r in rows),
                        "nowFour": sum(r["star"] == 4 for r in rows),
                        "isWeapon": bucket == "weapon",
                        "poolRole": five[0] if bucket == "role" else "",
                        "poolName": "常驻池" if bucket == "permanent" else "",
                        "bingWeapon": (
                            five[pool["path"]]
                            if bucket == "weapon" and pool["path"] >= 0
                            else ""
                        ),
                        "lifeNum": pool["fate"],
                    },
                },
            )
        # Original getEnd uses moment's 1..24 clock and endOf(day) in whole seconds.
        before_four = 0 < now.hour < 4
        state["day_expires"] = int(
            (midnight + timedelta(hours=4 if before_four else 28)).timestamp()
        ) - (0 if before_four else 1)
        state["last"] = now.timestamp()
        db.execute(
            "INSERT OR REPLACE INTO simulations VALUES(?,?,?)",
            (target.owner, context, json.dumps(state)),
        )
    return result
