"""Transactional game data in the plugin's own SQLite database."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

UID = re.compile(r"[1-9][0-9]{7,9}")
CARD_UID = re.compile(r"(?<![0-9])(?:18|[1-9])[0-9]{8}(?![0-9])")
NUMBER = re.compile(r"[0-9]+")
LIMIT = 32 * 1024 * 1024
WISH_SECTIONS = {"gs": "hk4e", "sr": "hkrpg"}
CHARACTER_POOLS = {"gs": "301", "sr": "11"}
WISH_POOLS = {
    "gs": {"100", "200", "301", "302", "400", "500"},
    "sr": {"1", "2", "11", "12", "21", "22"},
}
LEGACY_POOL_ORDER = {
    "gs": ("301", "302", "500", "200", "400", "100"),
    "sr": ("11", "12", "21", "22", "2", "1"),
}


def export_pull_id(record_id: str) -> str:
    """Expand historical millisecond IDs only at the export boundary."""
    return record_id + "000000" if len(record_id) == 13 else record_id


def stored_pull_id(
    db: sqlite3.Connection,
    owner: str,
    game: str,
    uid: str,
    pool: str,
    row: dict,
    incoming_ids: set[str],
) -> str:
    """Treat the expanded spelling as the same saved pull when the data matches."""
    current = row["id"]
    if len(current) == 13:
        alternate = export_pull_id(current)
    elif len(current) == 19 and current.endswith("000000"):
        alternate = current[:13]
    else:
        return current
    if alternate in incoming_ids:
        return current
    existing = db.execute(
        """SELECT id,record FROM pulls WHERE owner=? AND game=? AND uid=?
        AND (id=? OR (id=? AND pool=?)) ORDER BY id=? DESC LIMIT 1""",
        (owner, game, uid, current, alternate, pool, current),
    ).fetchone()
    if not existing or existing[0] == current:
        return current
    prior = json.loads(existing[1])
    item = "item_id" if row.get("item_id") and prior.get("item_id") else "name"
    if (
        prior.get("time") == row.get("time")
        and prior.get("gacha_type") == row.get("gacha_type")
        and row.get(item)
        and row.get(item) == prior.get(item)
    ):
        return alternate
    return current


def _legacy_timestamp_id(value: object) -> str:
    try:
        stamp = datetime.fromisoformat(str(value))
        if "T" not in str(value) and " " not in str(value):
            raise ValueError
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone(timedelta(hours=8)))
        millis = (stamp - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(
            milliseconds=1
        )
        if millis < 0:
            raise ValueError
    except (ValueError, OverflowError):
        raise ValueError("缺少有效记录 ID 或时间") from None
    return f"{millis}000000"


def _read_wish_file(raw: bytes) -> dict:
    if len(raw) > LIMIT:
        raise ValueError("文件超过 32 MiB")
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("需要 JSON 对象")
    return data


def _wish_games(data: dict) -> tuple[str, ...]:
    if any(key in data for key in (*WISH_SECTIONS.values(), "nap", "hk4e_ugc")):
        return tuple(
            game
            for game, key in WISH_SECTIONS.items()
            if key in data and data[key] != []
        )
    grouped = data.get("gachaLog")
    if isinstance(grouped, dict):
        pools = set(grouped)
    else:
        rows = data.get("list")
        pools = (
            {
                str(row.get("gacha_type") or row.get("uigf_gacha_type") or "")
                for row in rows
                if isinstance(row, dict)
            }
            if isinstance(rows, list)
            else set()
        )
    return tuple(
        game for game, allowed in WISH_POOLS.items() if pools and pools <= allowed
    )


def parse_records(raw: bytes, game: str) -> list[tuple[str, str, dict]]:
    """Normalize UIGF, SRGF and grouped gachaLog records before any writes.

    Parameters
    ----------
    raw : bytes
        UTF-8 encoded JSON attachment.
    game : str
        Game selected by the command, gs or sr.

    Returns
    -------
    list
        UID, normalized pool and record after legacy ID assignment.
    """
    return parse_wish_data(_read_wish_file(raw), game)


def parse_wish_data(
    data: dict, game: str, *, allow_empty: bool = False
) -> list[tuple[str, str, dict]]:
    """Validate decoded archive data, without applying the attachment size limit."""
    section = WISH_SECTIONS[game]
    batches = []
    legacy = False
    if any(key in data for key in (*WISH_SECTIONS.values(), "nap", "hk4e_ugc")):
        accounts = data.get(section, [])
        if not isinstance(accounts, list) or any(
            not isinstance(a, dict) for a in accounts
        ):
            raise ValueError("账号结构无效")
        batches = [(a, "", a.get("list")) for a in accounts]
    elif "gachaLog" in data:
        pools = data["gachaLog"]
        if not isinstance(pools, dict):
            raise ValueError("卡池列表无效")
        legacy = True
        order = dict.fromkeys((*LEGACY_POOL_ORDER[game], *pools))
        batches = [(data, pool, pools[pool]) for pool in order if pool in pools]
    elif "list" in data and isinstance(data.get("info", {}), dict):
        info = data.get("info", {})
        if "srgf_version" in info and game != "sr":
            raise ValueError("请使用星铁导入记录")
        batches = [(info, "", data["list"])]
    else:
        raise ValueError("文件没有所选游戏的抽卡记录")
    result = []
    seen_ids: dict[str, set[str]] = {}
    id_suffixes: Counter = Counter()
    for account, group, rows in batches:
        uid = account.get("uid")
        zone = account.get("timezone", account.get("region_time_zone"))
        lang = account.get("lang")
        if not isinstance(rows, list):
            raise ValueError("卡池数据须为数组")
        # Native pool files are newest-first; Yunzai numbers their ID collisions oldest-first.
        for row in reversed(rows) if legacy else rows:
            if not isinstance(row, dict):
                raise ValueError("记录结构无效")
            target = str(row.get("uid") or uid or "")
            if not UID.fullmatch(target) or (uid and str(uid) != target):
                raise ValueError("记录的 UID 不一致")
            pool = str(
                row.get("gacha_type") or group or row.get("uigf_gacha_type") or ""
            )
            if pool not in WISH_POOLS[game]:
                raise ValueError("游戏或卡池编号不匹配")
            effective = "301" if game == "gs" and pool == "400" else pool
            raw_id = row.get("id")
            record_id = str(raw_id) if raw_id is not None else ""
            if legacy and raw_id in (None, "", 0):
                record_id = _legacy_timestamp_id(row.get("time"))
            if legacy and NUMBER.fullmatch(record_id):
                used = seen_ids.setdefault(target, set())
                base = record_id
                while export_pull_id(record_id) in used:
                    id_suffixes[target, base] += 1
                    record_id = f"{base}00000{id_suffixes[target, base]}"
                used.add(export_pull_id(record_id))
            if (
                not NUMBER.fullmatch(record_id)
                or len(record_id) > 32
                or not row.get("time")
            ):
                raise ValueError("缺少有效记录 ID 或时间")
            if not (row.get("item_id") or row.get("name")):
                raise ValueError("记录缺少物品信息")
            clean = {
                k: str(row[k])
                for k in (
                    "item_id",
                    "name",
                    "item_type",
                    "rank_type",
                    "time",
                    "count",
                    "gacha_id",
                    "lang",
                )
                if row.get(k) is not None
            }
            if isinstance(lang, str) and lang:
                clean["_archive_lang"] = lang
                clean.setdefault("lang", lang)
            if type(zone) in (int, float) and -12 <= zone <= 14:
                clean["_archive_timezone"] = zone
            clean.update(
                id=record_id, uid=target, gacha_type=pool, uigf_gacha_type=effective
            )
            result.append((target, effective, clean))
    if not result and not allow_empty:
        raise ValueError("文件中没有抽卡记录")
    return result


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS bindings(
                    owner TEXT, game TEXT, uid TEXT, active INTEGER DEFAULT 0,
                    PRIMARY KEY(owner,game,uid));
                CREATE UNIQUE INDEX IF NOT EXISTS active_uid ON bindings(owner,game) WHERE active=1;
                CREATE TABLE IF NOT EXISTS accounts(owner TEXT,game TEXT,uid TEXT,
                    region TEXT,secret BLOB,PRIMARY KEY(owner,game,uid));
                CREATE TABLE IF NOT EXISTS pulls(owner TEXT,game TEXT,uid TEXT,id TEXT,pool TEXT,record TEXT,
                    PRIMARY KEY(owner,game,uid,id));
                CREATE TABLE IF NOT EXISTS character_log_times(
                    owner TEXT, game TEXT, uid TEXT, time_ns INTEGER NOT NULL,
                    PRIMARY KEY(owner,game,uid));
                CREATE TABLE IF NOT EXISTS avatars(game TEXT,uid TEXT,id TEXT,data TEXT,
                    PRIMARY KEY(game,uid,id));
                CREATE TABLE IF NOT EXISTS player_profile_times(
                    game TEXT,uid TEXT,profile_time INTEGER,mys_time INTEGER,
                    PRIMARY KEY(game,uid));
                CREATE TABLE IF NOT EXISTS player_headers(
                    game TEXT,uid TEXT,data TEXT NOT NULL,PRIMARY KEY(game,uid));
                CREATE TRIGGER IF NOT EXISTS remove_player_profile_times
                AFTER DELETE ON avatars
                WHEN NOT EXISTS (SELECT 1 FROM avatars WHERE game=OLD.game AND uid=OLD.uid)
                BEGIN
                    DELETE FROM player_profile_times WHERE game=OLD.game AND uid=OLD.uid;
                END;
                CREATE TRIGGER IF NOT EXISTS remove_player_header
                AFTER DELETE ON avatars
                WHEN NOT EXISTS (SELECT 1 FROM avatars WHERE game=OLD.game AND uid=OLD.uid)
                BEGIN
                    DELETE FROM player_headers WHERE game=OLD.game AND uid=OLD.uid;
                END;
                CREATE TABLE IF NOT EXISTS enemy_levels(owner TEXT PRIMARY KEY,level INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS aliases(owner TEXT,game TEXT,name TEXT,target TEXT,
                    PRIMARY KEY(owner,game,name));
            """
            )

    @contextmanager
    def connection(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=15)
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    def bind(self, owner: str, game: str, uid: str) -> None:
        if not UID.fullmatch(uid):
            raise ValueError("无效 UID")
        with self.connection(True) as db:
            self._select_uid(db, owner, game, uid)

    def bind_if_unset(self, owner: str, game: str, uid: str) -> None:
        """Record an inferred first UID without replacing a concurrent selection."""
        if not UID.fullmatch(uid):
            raise ValueError("无效 UID")
        with self.connection(True) as db:
            if not self._numbered_rows(db, owner, game):
                self._select_uid(db, owner, game, uid)

    @staticmethod
    def _select_uid(db: sqlite3.Connection, owner: str, game: str, uid: str) -> None:
        db.execute("UPDATE bindings SET active=0 WHERE owner=? AND game=?", (owner, game))
        db.execute(
            """INSERT INTO bindings VALUES(?,?,?,1)
               ON CONFLICT(owner,game,uid) DO UPDATE SET active=1""",
            (owner, game, uid),
        )

    @classmethod
    def _add_authorized_bindings(
        cls, db: sqlite3.Connection, owner: str, game: str, uids: list[str]
    ) -> None:
        """Add newly authorized roles while preserving this game's current UID."""
        db.executemany(
            """INSERT INTO bindings VALUES(?,?,?,0)
               ON CONFLICT(owner,game,uid) DO NOTHING""",
            ((owner, game, uid) for uid in uids),
        )
        if db.execute(
            "SELECT 1 FROM bindings WHERE owner=? AND game=? AND active=1", (owner, game)
        ).fetchone():
            return
        selected = db.execute(
            "SELECT uid FROM accounts WHERE owner=? AND game=? ORDER BY rowid LIMIT 1",
            (owner, game),
        ).fetchone()
        cls._select_uid(db, owner, game, selected[0])

    def bindings(self, owner: str, game: str) -> list[str]:
        with self.connection() as db:
            return [
                r[0]
                for r in db.execute(
                    "SELECT uid FROM bindings WHERE owner=? AND game=? ORDER BY active DESC,rowid",
                    (owner, game),
                )
            ]

    @staticmethod
    def _numbered_rows(db: sqlite3.Connection, owner: str, game: str) -> list:
        """Use the upstream credential order, then JavaScript's UID key order."""
        return db.execute(
            """SELECT uid, 1 AS protected, rowid AS position FROM accounts
               WHERE owner=:owner AND game=:game
               UNION ALL
               SELECT b.uid, 0, CASE WHEN CAST(b.uid AS INTEGER)<4294967295
                   THEN CAST(b.uid AS INTEGER) ELSE 4294967295+b.rowid END
               FROM bindings b WHERE b.owner=:owner AND b.game=:game AND NOT EXISTS
                   (SELECT 1 FROM accounts a WHERE a.owner=b.owner
                    AND a.game=b.game AND a.uid=b.uid)
               ORDER BY protected DESC,position""",
            {"owner": owner, "game": game},
        ).fetchall()

    def numbered_bindings(self, owner: str, game: str) -> list[str]:
        """Read the stable display order, independent of the selected account."""
        with self.connection() as db:
            return [uid for uid, *_ in self._numbered_rows(db, owner, game)]

    def uid_list_bindings(
        self, owner: str, games: tuple[str, ...]
    ) -> dict[str, tuple[str | None, list[tuple[str, bool]]]]:
        """Read active UIDs, credential labels and display order from one snapshot."""
        with self.connection() as db:
            db.execute("BEGIN")
            active = dict(
                db.execute(
                    "SELECT game,uid FROM bindings WHERE owner=? AND active=1", (owner,)
                )
            )
            result = {}
            for game in games:
                rows = [
                    (uid, bool(protected))
                    for uid, protected, _ in self._numbered_rows(db, owner, game)
                ]
                selected = active.get(game) or (rows[0][0] if rows else None)
                result[game] = selected, rows
            return result

    def change_numbered_binding(
        self, owner: str, game: str, index: int, *, delete: bool
    ) -> None:
        """Resolve and change a displayed UID in one transaction."""
        with self.connection(True) as db:
            rows = self._numbered_rows(db, owner, game)
            if not 1 <= index <= len(rows):
                raise ValueError("uid序号输入错误")
            uid, protected, _ = rows.pop(index - 1)
            if delete:
                if protected:
                    raise ValueError("CK对应UID无法直接删除，请通过【#删除ck】命令来删除")
                db.execute(
                    "DELETE FROM bindings WHERE owner=? AND game=? AND uid=?",
                    (owner, game, uid),
                )
                if not rows or db.execute(
                    "SELECT 1 FROM bindings WHERE owner=? AND game=? AND active=1",
                    (owner, game),
                ).fetchone():
                    return
                uid = rows[0][0]
            self._select_uid(db, owner, game, uid)

    def unbind(self, owner: str, game: str, index: int) -> str:
        with self.connection(True) as db:
            rows = db.execute(
                "SELECT uid FROM bindings WHERE owner=? AND game=? ORDER BY active DESC,rowid",
                (owner, game),
            ).fetchall()
            if not 1 <= index <= len(rows):
                raise ValueError("没有对应的 UID")
            uid = rows.pop(index - 1)[0]
            db.execute(
                "DELETE FROM bindings WHERE owner=? AND game=? AND uid=?",
                (owner, game, uid),
            )
            if rows:
                db.execute(
                    "UPDATE bindings SET active=1 WHERE owner=? AND game=? AND uid=?",
                    (owner, game, rows[0][0]),
                )
            return uid

    def import_records(
        self, owner: str, game: str, raw: bytes, *, refresh: bool = False
    ) -> tuple[int, Counter]:
        return self.import_record_file(owner, raw, game, refresh=refresh)[game]

    def import_record_file(
        self, owner: str, raw: bytes, game: str | None = None, *, refresh: bool = False
    ) -> dict[str, tuple[int, Counter]]:
        """Validate every selected game and write the file in one transaction."""
        return {
            key: (sum(read.values()), inserted)
            for key, (read, inserted) in self._import_record_file(
                owner, raw, game, refresh=refresh, report=False
            ).items()
        }

    def import_record_report(
        self, owner: str, raw: bytes, game: str | None = None
    ) -> dict[str, dict[str, int]]:
        """Import a file and report read counts by game and pool, including duplicates."""
        return {
            key: dict(read)
            for key, (read, _) in self._import_record_file(
                owner, raw, game, refresh=False, report=True
            ).items()
        }

    def _import_record_file(
        self, owner: str, raw: bytes, game: str | None, *, refresh: bool, report: bool
    ) -> dict[str, tuple[Counter, Counter]]:
        unsupported = "json文件内容错误：非统一祈愿记录标准"
        try:
            data = _read_wish_file(raw)
        except ValueError as error:
            if report and str(error) == "需要 JSON 对象":
                raise ValueError(unsupported) from None
            raise
        if report and not any(
            key in data for key in ("list", "gachaLog", *WISH_SECTIONS.values())
        ):
            raise ValueError(unsupported)
        if (
            report
            and "gachaLog" in data
            and "uid" in data
            and not any(
                key in data for key in ("list", *WISH_SECTIONS.values(), "nap", "hk4e_ugc")
            )
        ):
            self._validate_qq_native_records(data)
        games = (game,) if game else _wish_games(data)
        if not games:
            raise ValueError("文件没有可识别的原神或星铁抽卡记录")
        records = {}
        for key in games:
            rows = parse_wish_data(data, key, allow_empty=game is None)
            if rows:
                records[key] = rows
        if not records:
            raise ValueError("文件中没有抽卡记录")
        with self.connection(True) as db:
            return {
                key: (
                    Counter(pool for _, pool, _ in rows),
                    self._save_pull_records(db, owner, key, rows, refresh),
                )
                for key, rows in records.items()
            }

    @staticmethod
    def _validate_qq_native_records(data: dict) -> None:
        """Validate native uploads before the migration parser can synthesize IDs."""
        pools = data["gachaLog"]
        uid = str(data["uid"])
        required_text = ("time", "name", "item_type", "rank_type")
        if not isinstance(pools, dict) or any(
            not NUMBER.fullmatch(pool)
            or not isinstance(rows, list)
            or any(
                not isinstance(row, dict)
                or not isinstance(row.get("id"), str)
                or not NUMBER.fullmatch(row["id"])
                or not all(row.get(field) for field in required_text)
                or (row.get("uid") and str(row["uid"]) != uid)
                for row in rows
            )
            for pool, rows in pools.items()
        ):
            raise ValueError("抽卡记录格式异常，请检查卡池、UID 和记录 ID")
        if not any(pools.values()):
            raise ValueError("文件中没有抽卡记录")

    def _save_pull_records(
        self,
        db: sqlite3.Connection,
        owner: str,
        game: str,
        records: list[tuple[str, str, dict]],
        refresh: bool,
    ) -> Counter:
        counts = Counter()
        updated_character_logs = set()
        first = not db.execute(
            "SELECT 1 FROM bindings WHERE owner=? AND game=?", (owner, game)
        ).fetchone()
        for uid in dict.fromkeys(uid for uid, _, _ in records):
            db.execute(
                "INSERT OR IGNORE INTO bindings VALUES(?,?,?,?)",
                (owner, game, uid, int(first)),
            )
            first = False
        incoming_ids: dict[str, set[str]] = {}
        for uid, _, row in records:
            incoming_ids.setdefault(uid, set()).add(row["id"])
        for uid, pool, row in records:
            record_id = stored_pull_id(db, owner, game, uid, pool, row, incoming_ids[uid])
            if record_id != row["id"]:
                row = {**row, "id": record_id}
            record = json.dumps(row, ensure_ascii=False)
            cursor = db.execute(
                "INSERT OR IGNORE INTO pulls VALUES(?,?,?,?,?,?)",
                (owner, game, uid, row["id"], pool, record),
            )
            counts[pool] += cursor.rowcount
            if cursor.rowcount and pool == CHARACTER_POOLS[game]:
                updated_character_logs.add(uid)
            if refresh and not cursor.rowcount:
                db.execute(
                    """UPDATE pulls SET pool=?, record=json_patch(record,?)
                    WHERE owner=? AND game=? AND uid=? AND id=?""",
                    (pool, record, owner, game, uid, row["id"]),
                )
        stamp = time.time_ns()
        for uid in updated_character_logs:
            self._record_character_log_time(db, owner, game, uid, stamp, advance=True)
        return counts

    def records(self, owner: str, game: str, uid: str) -> list[dict]:
        with self.connection() as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT record FROM pulls WHERE owner=? AND game=? AND uid=? ORDER BY length(id),id",
                    (owner, game, uid),
                )
            ]

    def latest_character_log_uid(self, owner: str, game: str) -> str:
        """Find the latest timestamped character log, or fall back to insertion order."""
        with self.connection() as db:
            row = db.execute(
                """SELECT pulls.uid FROM pulls
                LEFT JOIN character_log_times USING(owner,game,uid)
                WHERE pulls.owner=? AND pulls.game=? AND pulls.pool=?
                GROUP BY pulls.uid, time_ns
                ORDER BY time_ns DESC, MAX(pulls.rowid) DESC LIMIT 1""",
                (owner, game, CHARACTER_POOLS[game]),
            ).fetchone()
            return row[0] if row else ""

    @staticmethod
    def _record_character_log_time(
        db: sqlite3.Connection,
        owner: str,
        game: str,
        uid: str,
        stamp: int,
        *,
        advance: bool,
    ) -> None:
        conflict = (
            "DO UPDATE SET time_ns=MAX(time_ns,excluded.time_ns)" if advance else "DO NOTHING"
        )
        db.execute(
            "INSERT INTO character_log_times VALUES(?,?,?,?) "
            "ON CONFLICT(owner,game,uid) " + conflict,
            (owner, game, uid, stamp),
        )

    def save_avatars(
        self,
        game: str,
        uid: str,
        avatars: dict,
        *,
        talents_only: bool = False,
        profile_time: int | None = None,
        header: dict | None = None,
    ) -> None:
        if not UID.fullmatch(uid) or not avatars:
            raise ValueError("没有可保存的展柜角色")
        with self.connection(True) as db:
            for key, data in avatars.items():
                if (
                    not isinstance(data, dict)
                    or not str(key).isdigit()
                    or str(data.get("id")) != str(key)
                ):
                    raise ValueError("展柜角色数据异常")
                if talents_only:
                    previous = db.execute(
                        "SELECT data FROM avatars WHERE game=? AND uid=? AND id=?",
                        (game, uid, str(key)),
                    ).fetchone()
                    if previous:
                        saved = json.loads(previous[0])
                        if levels := data.get("talent"):
                            saved["talent"] = {**(saved.get("talent") or {}), **levels}
                        if "_talent" in data:
                            saved["_talent"] = data["_talent"]
                        data = saved
                db.execute(
                    """INSERT INTO avatars VALUES(?,?,?,?)
                    ON CONFLICT(game,uid,id) DO UPDATE SET data=excluded.data""",
                    (game, uid, str(key), json.dumps(data, ensure_ascii=False)),
                )
            if profile_time is not None and not talents_only:
                db.execute(
                    """INSERT INTO player_profile_times(game,uid,profile_time) VALUES(?,?,?)
                    ON CONFLICT(game,uid) DO UPDATE SET profile_time=excluded.profile_time""",
                    (game, uid, profile_time),
                )
            if header and not talents_only:
                self._write_player_header(db, game, uid, header, backfill=False)

    def merge_battle_avatars(self, uid: str, avatars: dict) -> dict:
        """Refresh summary details without replacing a stored full showcase."""
        if not UID.fullmatch(uid) or not avatars:
            raise ValueError("没有可保存的展柜角色")
        visible = {}
        with self.connection(True) as db:
            for key, fresh in avatars.items():
                key = str(key)
                if (
                    not isinstance(fresh, dict)
                    or not key.isdigit()
                    or str(fresh.get("id")) != key
                ):
                    raise ValueError("展柜角色数据异常")
                row = db.execute(
                    "SELECT data FROM avatars WHERE game='gs' AND uid=? AND id=?",
                    (uid, key),
                ).fetchone()
                previous = json.loads(row[0]) if row else {}
                saved = dict(previous or fresh)
                display = dict(fresh)
                if previous:
                    for field in (
                        "level",
                        "cons",
                        "fetter",
                        "costume",
                        "elem",
                        "_update",
                    ):
                        if fresh.get(field) is not None:
                            saved[field] = fresh[field]
                    if fresh.get("promote") is not None:
                        saved["promote"] = max(
                            int(previous.get("promote") or 0), int(fresh["promote"])
                        )
                    for field in ("talent", "artis", "weapon", "mysArtis"):
                        if not saved.get(field) and fresh.get(field):
                            saved[field] = fresh[field]
                        if not display.get(field) and previous.get(field):
                            display[field] = previous[field]
                    if fresh.get("mysArtis") or fresh.get("artis"):
                        saved["mysArtis"] = fresh.get("mysArtis") or fresh["artis"]
                    display["talent"] = {
                        **(previous.get("talent") or {}),
                        **(fresh.get("talent") or {}),
                    }
                db.execute(
                    """INSERT INTO avatars VALUES('gs',?,?,?)
                    ON CONFLICT(game,uid,id) DO UPDATE SET data=excluded.data""",
                    (uid, key, json.dumps(saved, ensure_ascii=False)),
                )
                visible[key] = display
        return visible

    @staticmethod
    def _read_player_header(db: sqlite3.Connection, game: str, uid: str) -> dict:
        row = db.execute(
            "SELECT data FROM player_headers WHERE game=? AND uid=?", (game, uid)
        ).fetchone()
        return json.loads(row[0]) if row else {}

    @classmethod
    def _write_player_header(
        cls, db: sqlite3.Connection, game: str, uid: str, header: dict, *, backfill: bool
    ) -> None:
        fields = {}
        for key in ("name", "level", "word", "face", "card", "sign"):
            value = header.get(key)
            if isinstance(value, str) and value.strip():
                fields[key] = value
            elif key not in {"name", "sign"} and type(value) is int and value > 0:
                fields[key] = value
        if not fields:
            return
        previous = cls._read_player_header(db, game, uid)
        merged = {**fields, **previous} if backfill else {**previous, **fields}
        db.execute(
            """INSERT INTO player_headers VALUES(?,?,?)
            ON CONFLICT(game,uid) DO UPDATE SET data=excluded.data""",
            (game, uid, json.dumps(merged, ensure_ascii=False)),
        )

    def backfill_player_header(self, game: str, uid: str, header: dict) -> None:
        """Fill missing public fields from a legacy snapshot without rewinding them."""
        with self.connection(True) as db:
            self._write_player_header(db, game, uid, header, backfill=True)

    def player_header(self, game: str, uid: str) -> dict:
        """Read the last known public player information by game and UID."""
        with self.connection() as db:
            return self._read_player_header(db, game, uid)

    def player_profile_times(self, game: str, uid: str) -> dict[str, int]:
        """Return the stored player-level Unix timestamps in milliseconds."""
        with self.connection() as db:
            row = db.execute(
                "SELECT profile_time,mys_time FROM player_profile_times WHERE game=? AND uid=?",
                (game, uid),
            ).fetchone()
        return {kind: stamp for kind, stamp in zip(("profile", "mys"), row or ()) if stamp}

    def avatars(self, game: str, uid: str) -> dict:
        with self.connection() as db:
            return {
                k: json.loads(v)
                for k, v in db.execute(
                    "SELECT id,data FROM avatars WHERE game=? AND uid=?", (game, uid)
                )
            }

    def enemy_level(self, owner: str, level: int | None = None) -> int:
        """Read or update the player's damage calculation target level."""
        with self.connection(level is not None) as db:
            if level is not None:
                db.execute(
                    "INSERT OR REPLACE INTO enemy_levels VALUES(?,?)", (owner, level)
                )
            row = db.execute(
                "SELECT level FROM enemy_levels WHERE owner=?", (owner,)
            ).fetchone()
            return row[0] if row else 103

    def character_aliases(self, account: str) -> dict[str, dict[str, str]]:
        """Read one robot's character names for a single game-rule request."""
        result = {"gs": {}, "sr": {}}
        with self.connection() as db:
            for game, name, role in db.execute(
                """SELECT game,name,target FROM aliases
                WHERE owner=? AND game IN ('gs','sr') ORDER BY rowid""",
                ("account:" + account,),
            ):
                result[game].setdefault(name.lower(), role)
        return result

    def alias(self, owner: str, game: str, name: str, target: str | None = None) -> str:
        with self.connection(target is not None) as db:
            if target is not None:
                db.execute(
                    "INSERT OR REPLACE INTO aliases VALUES(?,?,?,?)",
                    (owner, game, name, target),
                )
            row = db.execute(
                "SELECT target FROM aliases WHERE owner=? AND game=? AND name=?",
                (owner, game, name),
            ).fetchone()
            if row:
                return row[0]
            lowered = name.lower()
            for alias, value in db.execute(
                "SELECT name,target FROM aliases WHERE owner=? AND game=? ORDER BY rowid",
                (owner, game),
            ):
                if alias.lower() == lowered:
                    return value
            return name
