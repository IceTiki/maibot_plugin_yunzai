"""Address subscriptions by QQ peer so imported settings resolve in a new MaiBot host."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import datetime

from .store import Store
from .transport import Target


DEFAULT_PUSH_TIME = "0 0/5 * * * ?"


def next_push(expression: str, now: datetime) -> float:
    """Resolve the next wall-clock occurrence of a five- or six-field Yunzai schedule."""
    from croniter import croniter

    if not isinstance(expression, str) or len(expression.split()) not in (5, 6):
        raise ValueError("公告推送时间须为五段或六段 cron 表达式")
    return croniter(expression, now, second_at_beginning=True).get_next(float)


def due_schedules(
    now: datetime, expressions: set[str], deadlines: dict[str, float]
) -> tuple[set[str], float]:
    """Advance due schedules once, skipping missed occurrences after host sleep."""
    stamp = now.timestamp()
    due = {
        expr for expr in expressions if expr in deadlines and deadlines[expr] <= stamp
    }
    for expr in expressions:
        if expr in due or expr not in deadlines:
            try:
                deadlines[expr] = next_push(expr, now)
            except ValueError:
                deadlines.pop(expr, None)
                due.discard(expr)
    for expired in deadlines.keys() - expressions:
        del deadlines[expired]
    return due, max(0, min(deadlines.values(), default=stamp + 300) - stamp)


def subscription_key(target: Target) -> str:
    return json.dumps(
        [
            target.platform,
            target.account,
            "group" if target.group else "private",
            target.group or target.user,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def ensure_subscriptions(
    store: Store, *, group_scope: tuple[str, str] | None = None
) -> None:
    with store.connection(True) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS news_settings(account TEXT PRIMARY KEY,data TEXT)"
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS subscriptions(stream TEXT,game TEXT,kind TEXT,target TEXT,last TEXT,
            PRIMARY KEY(stream,game,kind))"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS push_leases(stream TEXT,game TEXT,kind TEXT,expires INTEGER,PRIMARY KEY(stream,game,kind))"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS news_deliveries(
            stream TEXT,game TEXT,post TEXT,expires INTEGER,
            PRIMARY KEY(stream,game,post))"""
        )
        query = "SELECT * FROM subscriptions"
        params = ()
        if group_scope is not None:
            query += """
                WHERE CASE WHEN json_valid(target) THEN
                    json_extract(target,'$.platform')='qq'
                    AND json_extract(target,'$.account')=?
                    AND json_extract(target,'$.group')=?
                END
            """
            params = group_scope
        for stream, game, kind, raw, last in db.execute(query, params).fetchall():
            key = subscription_key(Target(**json.loads(raw)))
            if key != stream:
                db.execute(
                    "INSERT OR IGNORE INTO subscriptions VALUES(?,?,?,?,?)",
                    (key, game, kind, raw, last),
                )
                db.execute(
                    "DELETE FROM subscriptions WHERE stream=? AND game=? AND kind=?",
                    (stream, game, kind),
                )


def _record_subscription_receipt(
    db: sqlite3.Connection, stream: str, game: str, kind: str
) -> int:
    db.execute("CREATE TABLE IF NOT EXISTS migration_receipts(key TEXT PRIMARY KEY)")
    receipt = json.dumps(
        ["subscription", stream, game, kind], ensure_ascii=False, separators=(",", ":")
    )
    return db.execute(
        "INSERT OR IGNORE INTO migration_receipts VALUES(?)", (receipt,)
    ).rowcount


def unsubscribe(store: Store, target: Target, game: str, kind: str) -> None:
    """Remove the subscription and preserve explicit group opt-outs during import."""
    stream = subscription_key(target)
    with store.connection(True) as db:
        removed = db.execute(
            "DELETE FROM subscriptions WHERE stream=? AND game=? AND kind=?",
            (stream, game, kind),
        ).rowcount
        if removed and target.group:
            _record_subscription_receipt(db, stream, game, kind)


def subscribe(
    store: Store, target: Target, game: str, kind: str, *, from_snapshot: bool = False
) -> int:
    """Subscribe once per snapshot identity, allowing explicit later resubscription."""
    stream = subscription_key(target)
    with store.connection(True) as db:
        if from_snapshot and not _record_subscription_receipt(db, stream, game, kind):
            return 0
        return db.execute(
            "INSERT OR IGNORE INTO subscriptions VALUES(?,?,?,?,?)",
            (
                stream,
                game,
                kind,
                json.dumps(asdict(target), ensure_ascii=False),
                "",
            ),
        ).rowcount
