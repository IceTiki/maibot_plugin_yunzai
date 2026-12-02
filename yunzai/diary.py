"""Persist and render Traveler's Diary and Trailblaze Monthly Calendar reports."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from .hoyo import Vault
from .media import MiaoView
from .store import Store

CN = timezone(timedelta(hours=8))
COLORS = [
    "#73a9c6",
    "#d56565",
    "#70b2b4",
    "#bd9a5a",
    "#739970",
    "#7a6da7",
    "#597ea0",
    "#ffb6c1",
]
ACTIONS = [
    "other",
    "adventure_reward",
    "space_reward",
    "daily_reward",
    "abyss_reward",
    "mail_reward",
    "event_reward",
    "combat_reward",
]
MONTHS = "一 二 三 四 五 六 七 八 九 十 十一 十二".split()
MONTH_ARGUMENT = r"[0-9一二两三四五六七八九十]*月*"
PATTERN = (
    r"(?:(?:去年|今年|\d{4}年)?(?:原石|札记|(?:星铁)?星琼)统计"
    rf"|(?:原石札记|原石|札记|(?:星铁)?星琼|账本){MONTH_ARGUMENT})"
)
RAW_PATTERN = (
    rf"^(?:(?:#原石|#*(?:札记|(?:星铁)?星琼)){MONTH_ARGUMENT}"
    r"|#*(?:去年|今年|\d{4}年)?(?:原石|札记|(?:星铁)?星琼)统计)$"
)


def query_command(text: str) -> tuple[str, str] | None:
    """Map a native command to its ledger game and normalized body."""
    if not re.fullmatch(RAW_PATTERN, text):
        return None
    cmd = text.lstrip("#").replace("星铁星琼", "星琼")
    return ("sr" if "星琼" in cmd else "gs"), cmd


def recent(now: datetime, count: int = 3) -> list[tuple[int, int]]:
    """Return calendar months in descending order across year boundaries."""
    index = now.year * 12 + now.month - 1
    return [(n // 12, n % 12 + 1) for n in range(index, index - count, -1)]


def keys(game: str) -> tuple[str, str]:
    return ("hcoin", "rails_pass") if game == "sr" else ("primogems", "mora")


def schema(store: Store) -> None:
    with store.connection(True) as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS diaries(account TEXT,game TEXT,uid TEXT,year INTEGER,
            month INTEGER,data TEXT,PRIMARY KEY(account,game,uid,year,month))"""
        )


def save(
    store: Store, account: str, game: str, uid: str, year: int, month: int, data: dict
) -> None:
    """Keep the numeric monthly snapshot separate from display formatting."""
    first, second = keys(game)
    values = data["month_data"]
    if (
        any(int(values["current_" + k]) < 0 for k in (first, second))
        or not 1 <= month <= 12
    ):
        raise ValueError("札记数据异常")
    with store.connection(True) as db:
        db.execute(
            """INSERT INTO diaries VALUES(?,?,?,?,?,?)
            ON CONFLICT(account,game,uid,year,month) DO UPDATE SET data=excluded.data
            WHERE COALESCE(json_extract(diaries.data, '$.isUpdate'), 0) != 1""",
            (account, game, uid, year, month, json.dumps(data, ensure_ascii=False)),
        )


def categories(game: str, rows: list) -> list:
    output = []
    for item in rows:
        action = str(item.get("action", ""))
        i = (
            ACTIONS.index(action)
            if game == "sr" and action in ACTIONS
            else int(item.get("action_id", 0))
        )
        color = COLORS[i] if 0 <= i < len(COLORS) else COLORS[0]
        output.append(
            {
                **item,
                "action_id": i,
                "action_name": (
                    str(item.get("action_name", ""))[:4]
                    if game == "sr"
                    else item.get("action_name", "")
                ),
                "color": color,
            }
        )
    return output


def _fixed(value: float, places: int) -> str:
    """Format a JS Number.toFixed value using the same halfway rule."""
    return str(
        Decimal.from_float(value).quantize(
            Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP
        )
    )


def month_view(data: dict, game: str, uid: str, month: int, now: datetime) -> MiaoView:
    """Prepare original visible totals and structured chart series for one month."""
    a, b = keys(game)
    counts = dict(data["month_data"])
    rows = categories(game, counts.get("group_by", []))
    counts["group_by"] = rows
    for prefix in ("current_", "last_"):
        first, second = prefix + a, prefix + b
        counts["gacha" if prefix == "current_" else "last_gacha"] = _fixed(
            counts[first] / 160, 0
        )
        if counts[first] > 10000:
            counts[first] = f"{_fixed(counts[first] / 10000, 2)} w"
        if counts[second] > 10000:
            counts[second] = f"{_fixed(counts[second] / 10000, 1)} w"
    day = f"{month}月" + (f"{now.day}号" if month == now.month else "")
    return MiaoView(
        "ledger",
        {
            "game": game,
            "uid": uid,
            "data": {
                "uid": uid,
                "day": day,
                "srday": "星期" + "一二三四五六日"[now.weekday()],
                "nowDay": now.strftime("%Y年%m月%d日"),
                "month_data": counts,
                "group_by": rows,
                "color": [r["color"] for r in rows],
            },
        },
    )


def year_view(
    records: list, game: str, uid: str, year: int | None, total_months: int
) -> MiaoView | str:
    if not records:
        return "暂无该年份的札记记录"
    first, second = keys(game)
    monthly = []
    totals = {}
    currency = 0
    other = 0
    best_month = best_other = None
    for y, m, data in records:
        v = data["month_data"]
        primary = int(v["current_" + first])
        secondary = int(v["current_" + second])
        currency += primary
        other += secondary
        point = {
            "value": primary,
            "year": str(y),
            "month": str(m),
            "name": "星琼" if game == "sr" else "原石",
        }
        monthly.append(point)
        if best_month is None or primary > best_month["value"]:
            best_month = point
        if best_other is None or secondary > best_other["value"]:
            best_other = {"month": str(m), "value": secondary}
        for item in categories(game, v.get("group_by", [])):
            name = item["action_name"] if game == "sr" else item["action"]
            row = totals.setdefault(
                name,
                {
                    "action": name,
                    "action_id": item["action_id"],
                    "num": 0,
                    "color": item["color"],
                },
            )
            row["num"] += item["num"]
    pie = sorted(totals.values(), key=lambda row: -row["num"])
    monthly.sort(key=lambda row: (int(row["year"]), int(row["month"])))
    return MiaoView(
        "ledgerCount",
        {
            "game": game,
            "uid": uid,
            "data": {
                "uid": uid,
                "yearText": f"{year}年-" if year else "",
                "allPrimogemsShow": _fixed(currency / 10000, 2) + "w",
                "allGacha": int(currency / 160 + (other if game == "sr" else 0) + 0.5),
                "allMora": f"{other}张" if game == "sr" else f"{int(other/10000+0.5)}w",
                "maxPrimogems": best_month,
                "maxMora": best_other,
                "group_by": pie,
                "pieData": pie,
                "primogemsMonth": monthly,
                "color": [v["color"] for v in pie],
                "hasMore": not year and total_months >= 12,
            },
        },
    )


def cached_months(store: Store, account: str, game: str, uid: str) -> dict:
    with store.connection() as db:
        return {
            (y, m): json.loads(data)
            for y, m, data in db.execute(
                "SELECT year,month,data FROM diaries WHERE account=? AND game=? AND uid=?",
                (account, game, uid),
            )
        }


async def refresh(
    vault: Vault,
    owner: str,
    account: str,
    game: str,
    uid: str,
    months: list[tuple[int, int]],
    now: datetime,
) -> dict:
    """Cache the latest income and reuse finalized historical months."""
    store = vault.store
    schema(store)
    client = vault.client(owner, game, uid)
    cached = cached_months(store, account, game, uid)
    for y, m in months:
        finished = (y, m) < (now.year, now.month)
        if finished and cached.get((y, m), {}).get("isUpdate") is True:
            continue
        raw = await client.request_ledger(
            int(uid), game=client.default_game, month=y * 100 + m if game == "sr" else m
        )
        save(store, account, game, uid, y, m, {**raw, "isUpdate": finished})
    return cached_months(store, account, game, uid)


async def archive(vault: Vault, account: str, game: str) -> tuple[int, int]:
    """Archive credential-backed UIDs belonging to this bot, once per UID."""
    import asyncio

    with vault.store.connection() as db:
        rows = db.execute(
            """SELECT uid,owner FROM accounts WHERE json_extract(owner,'$[1]')=?
                           AND game=? ORDER BY uid,rowid""",
            (account, game),
        ).fetchall()
    finished = set()
    now = datetime.now(CN)
    for uid, owner in rows:
        if uid in finished:
            continue
        try:
            await refresh(vault, owner, account, game, uid, recent(now), now)
        except Exception:
            pass
        else:
            finished.add(uid)
        if len(rows) > 1:
            await asyncio.sleep(0.5)
    return len(finished), len({uid for uid, _ in rows})


async def report(
    vault: Vault,
    owner: str,
    account: str,
    game: str,
    uid: str,
    cmd: str,
    *,
    backfill: Callable[[list[tuple[int, int]], datetime], None] | None = None,
):
    """Read live monthly income and backfill available months for historical reports."""
    now = datetime.now(CN)
    latest = recent(now)
    view_months = latest
    stats = cmd.endswith("统计")
    selected = now.month
    if not stats:
        word = re.sub(r"原石|星铁|星琼|札记|账本|月", "", cmd).replace("两", "二")
        if word.isdecimal():
            digits = word.lstrip("0")
            if 1 <= len(digits) <= 2:
                selected = int(digits)
        elif word in MONTHS:
            selected = MONTHS.index(word) + 1
        if not 1 <= selected <= 12:
            selected = now.month
        view_months = [(y, m) for y, m in latest if m == selected]
        if not view_months:
            return "札记仅支持查询最近三个月的数据"
    requested_year = (
        now.year - 1
        if cmd.startswith("去年")
        else (
            now.year
            if cmd.startswith("今年")
            else int(cmd[:4]) if re.match(r"\d{4}年", cmd) else None
        )
    )
    if requested_year is not None:
        vault.credential(owner, game, uid)
        schema(vault.store)
        cached = cached_months(vault.store, account, game, uid)
        label = "星琼" if game == "sr" else "原石"
        if not cached:
            return f"暂无{label}数据，请先发送 " + (
                "*星琼" if game == "sr" else "#原石"
            )
        records = [
            (y, m, cached[y, m]) for y, m in sorted(cached) if y == requested_year
        ]
        if not records:
            return f"uid：{uid} {requested_year}年无{label}统计数据！"
        return year_view(records, game, uid, requested_year, len(cached))
    cached = await refresh(vault, owner, account, game, uid, view_months, now)
    if not stats:
        viewed = view_months[0]
        view = month_view(cached[viewed], game, uid, selected, now)
        if backfill is not None:
            backfill([month for month in latest if month != viewed], now)
        return view
    records = [(y, m, cached[y, m]) for y, m in recent(now, 12) if (y, m) in cached]
    return year_view(records, game, uid, None, len(cached))
