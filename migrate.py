"""Read a stopped Yunzai snapshot and import persistent data in one transaction."""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import re
import sqlite3
import tempfile
import time
from collections import Counter
from contextlib import closing, contextmanager
from itertools import groupby
from pathlib import Path
from typing import Iterator

from cryptography.fernet import InvalidToken

from yunzai.payments import Payments
from yunzai.legacy import import_settings, rank_snapshot
from yunzai.hoyo import Vault, is_overseas_uid
from yunzai.diary import save as save_diary, schema as diary_schema
from yunzai.chat_tools import ChatTools, message_parts
from yunzai.store import CHARACTER_POOLS, Store, UID, parse_wish_data, stored_pull_id
from yunzai.simulation import import_sessions
from yunzai.status import import_history as import_status_history
from yunzai.transport import Target


class MigrationStore(Store):
    """Share one transaction across every imported file and model."""

    def __init__(self, dest: Store, db: sqlite3.Connection):
        self.path = dest.path
        self.db = db
        db.execute(
            "CREATE TABLE IF NOT EXISTS migration_receipts(key TEXT PRIMARY KEY)"
        )

    @contextmanager
    def connection(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        yield self.db

    def first_import(self, kind: str, *identity: str | int) -> bool:
        """Record the logical source row in the same transaction as its import."""
        key = json.dumps([kind, *identity], ensure_ascii=False, separators=(",", ":"))
        return bool(
            self.db.execute(
                "INSERT OR IGNORE INTO migration_receipts VALUES(?)", (key,)
            ).rowcount
        )

    def add_binding(self, owner: str, game: str, uid: str) -> int:
        """Add a legacy UID without changing a current selection."""
        if not UID.fullmatch(uid):
            raise ValueError("无效 UID")
        if not self.first_import("binding", owner, game, uid):
            return 0
        return self.db.execute(
            """INSERT OR IGNORE INTO bindings
            SELECT ?,?,?,NOT EXISTS (
                SELECT 1 FROM bindings WHERE owner=? AND game=?
            )""",
            (owner, game, uid, owner, game),
        ).rowcount

    def import_pulls(
        self, owner: str, game: str, data: dict, *, character_mtime: int = 0
    ) -> tuple[int, int]:
        """Add unseen pull IDs without recreating previously imported rows."""
        records = parse_wish_data(data, game)
        for uid in dict.fromkeys(uid for uid, _, _ in records):
            self.add_binding(owner, game, uid)
        incoming_ids: dict[str, set[str]] = {}
        for uid, _, row in records:
            incoming_ids.setdefault(uid, set()).add(row["id"])
        added = 0
        touched_character_logs = {}
        timed_logs = {
            uid for (uid,) in self.db.execute(
                "SELECT uid FROM character_log_times WHERE owner=? AND game=?", (owner, game)
            )
        } if character_mtime else set()
        for uid, pool, row in records:
            record_id = row["id"]
            first = self.first_import("pull", owner, game, uid, record_id)
            character = bool(character_mtime and pool == CHARACTER_POOLS[game])
            if not first and (
                not character or uid in timed_logs or uid in touched_character_logs
            ):
                continue
            stored_id = stored_pull_id(self.db, owner, game, uid, pool, row, incoming_ids[uid])
            inserted = 0
            if first and stored_id == record_id:
                inserted = self.db.execute(
                    "INSERT OR IGNORE INTO pulls VALUES(?,?,?,?,?,?)",
                    (
                        owner,
                        game,
                        uid,
                        record_id,
                        pool,
                        json.dumps(row, ensure_ascii=False),
                    ),
                ).rowcount
                added += inserted
            if character and (inserted or uid not in timed_logs):
                present = inserted or self.db.execute(
                    "SELECT 1 FROM pulls WHERE owner=? AND game=? AND uid=? AND id=? AND pool=?",
                    (owner, game, uid, stored_id, pool),
                ).fetchone()
                if present:
                    touched_character_logs[uid] = bool(inserted or touched_character_logs.get(uid))
        for uid, advance in touched_character_logs.items():
            self._record_character_log_time(
                self.db, owner, game, uid, character_mtime, advance=advance
            )
        return len(records), added


def import_credential(
    store: MigrationStore,
    vault: Vault,
    owner: str,
    game: str,
    uid: str,
    cookie: str,
    counts: Counter,
) -> None:
    """Import once, or repair the previous algorithm's region for the same cookie."""
    identity = (owner, game, uid)
    region = "os" if is_overseas_uid(game, uid) else "cn"
    previous_region = "os" if uid[0] in "6789" else "cn"
    current = store.db.execute(
        "SELECT region,secret FROM accounts WHERE owner=? AND game=? AND uid=?",
        identity,
    ).fetchone()
    if store.first_import("credential", *identity):
        if current is None:
            vault.save(*identity, region, cookie)
            counts["凭据绑定"] += 1
        # Remember the new importer saw this identity, including pre-existing rows.
        store.first_import("credential-region-v2", *identity)
        return
    if current is None or previous_region == region or current[0] != previous_region:
        return
    if not vault.keyfile.is_file():
        return
    try:
        plaintext = vault.cipher().decrypt(current[1])
    except (InvalidToken, OSError, TypeError, ValueError):
        return
    if not hmac.compare_digest(plaintext, cookie.encode()):
        return
    if not store.first_import("credential-region-v2", *identity):
        return
    store.db.execute(
        "UPDATE accounts SET region=? WHERE owner=? AND game=? AND uid=?",
        (region, *identity),
    )
    # A status obtained from the old endpoint must be verified again.
    store.db.execute(
        "DELETE FROM account_state WHERE owner=? AND game=? AND uid=? AND fingerprint=?",
        (*identity, hashlib.sha256(current[1]).hexdigest()),
    )
    counts["凭据区服修正"] += 1


def migrate_player_times(
    store: MigrationStore,
    game: str,
    uid: str,
    player: dict,
    *,
    has_source_avatars: bool,
) -> None:
    """Backfill original player times once without replacing newer local times."""
    times = {}
    for field in ("profile", "mys"):
        stamp = str(player.get("_" + field, ""))
        if (
            stamp.isascii()
            and stamp.isdecimal()
            and len(stamp) <= 15
            and 0 < int(stamp) <= 253_402_271_999_999
            and store.first_import("player_time", game, uid, field)
        ):
            times[field] = int(stamp)
    if times and has_source_avatars:
        store.db.execute(
            """INSERT INTO player_profile_times VALUES(?,?,?,?)
            ON CONFLICT(game,uid) DO UPDATE SET
              profile_time=coalesce(player_profile_times.profile_time,excluded.profile_time),
              mys_time=coalesce(player_profile_times.mys_time,excluded.mys_time)""",
            (game, uid, times.get("profile"), times.get("mys")),
        )


def migrate_phrases(
    store: Store, root: Path, account: str, *, group: str | None = None
) -> int:
    """Import legacy keyword variants and locally stored media with retry deduplication."""
    if not root.is_dir():
        return 0
    count = 0
    root = root.resolve()
    media_root = root
    if group is None:
        paths = sorted(root.glob("*.json"))
    else:
        selected = root / f"{group}.json"
        if selected.resolve() != selected:
            raise ValueError("目标群词条 JSON 不能链接到其他路径")
        if not selected.is_file():
            return 0
        paths = [selected]
        media_root = root / group
    scope = None if group is None else (account, group)
    ChatTools(store, phrase_scope=scope)
    with store.connection(True) as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS migrated_phrases(
            account TEXT,grp TEXT,word TEXT,ordinal INTEGER,digest TEXT,
            PRIMARY KEY(account,grp,word,ordinal,digest))"""
        )
        for path in paths:
            grp = path.stem
            if grp != "global" and not grp.isdecimal():
                continue
            for word, variants in json.loads(path.read_bytes()).items():
                for i, parts in enumerate(variants):
                    migrated = []
                    for part in parts:
                        kind = part["type"]
                        if kind in {"image", "record", "video", "mface"} and part.get(
                            "file"
                        ):
                            file = (root / part["file"]).resolve()
                            if (
                                not file.is_relative_to(media_root)
                                or not file.is_file()
                            ):
                                raise ValueError("词条引用的媒体文件缺失或超出快照目录")
                            migrated.append(
                                {
                                    "type": "image" if kind == "mface" else kind,
                                    "data": {
                                        "file": "base64://"
                                        + base64.b64encode(file.read_bytes()).decode()
                                    },
                                }
                            )
                        elif kind in {"text", "at", "face"}:
                            migrated.extend(
                                message_parts([{"type": kind, "data": part}], account)
                            )
                        else:
                            raise ValueError("词条含未识别的消息段")
                    payload = json.dumps(migrated, ensure_ascii=False)
                    digest = hashlib.sha256(payload.encode()).hexdigest()
                    row = db.execute(
                        "INSERT OR IGNORE INTO migrated_phrases VALUES(?,?,?,?,?)",
                        (account, grp, word, i, digest),
                    )
                    if row.rowcount:
                        db.execute(
                            "INSERT INTO phrases(account,grp,word,parts) VALUES(?,?,?,?)",
                            (account, grp, word, payload),
                        )
                        count += 1
        if count:
            ChatTools.seed_phrase_order(db, account, group)
    return count


def validate_group_scope(
    group: str | None, *, credentials: bool, simulations: bool, status: bool
) -> None:
    if group is None:
        return
    if not re.fullmatch(r"[1-9][0-9]*", group):
        raise ValueError("--group-only 必须指定有效的数字 QQ 群号")
    if credentials or simulations or status:
        raise ValueError(
            "--group-only 不能与 --with-credentials、--simulation-snapshot "
            "或 --status-snapshot 一起使用"
        )


def migrate(
    snapshot: Path,
    account: str,
    dest: Store,
    credentials: bool = False,
    ranks: Path | None = None,
    settings: Path | None = None,
    simulations: Path | None = None,
    status_snapshot: Path | None = None,
    *,
    group_only: str | None = None,
) -> Counter:
    """Import file-backed panels, pulls and bindings from a Yunzai data directory."""
    counts = Counter()
    validate_group_scope(
        group_only,
        credentials=credentials,
        simulations=simulations is not None,
        status=status_snapshot is not None,
    )
    if not snapshot.is_dir() or (
        group_only is None
        and not any(
            (snapshot / n).exists()
            for n in (
                "db",
                "PlayerData",
                "gachaJson",
                "srJson",
                "messageJson",
                "payLog",
                "NoteData",
                "SR_NoteData",
            )
        )
    ):
        raise ValueError("请指定旧云崽的 data 快照目录")

    def owner(qq: str) -> str:
        return Target("qq", account, qq, "", "", "").owner

    with dest.connection(True) as db:
        store = MigrationStore(dest, db)
        counts["词条新增"] += migrate_phrases(
            store, snapshot / "messageJson", account, group=group_only
        )
        if ranks:
            counts["群排行成员新增"] = rank_snapshot(
                store, account, json.loads(ranks.read_bytes()), group=group_only
            )
        if simulations:
            counts["模拟十连会话新增"] = import_sessions(
                store, account, json.loads(simulations.read_bytes())
            )
        if status_snapshot:
            counts["旧端状态统计变更天数"] = import_status_history(
                store, account, json.loads(status_snapshot.read_bytes())
            )
        if settings:
            counts.update(import_settings(store, account, settings, group=group_only))
        if group_only is not None:
            return counts
        for path in sorted((snapshot / "payLog").glob("*.yaml")):
            import yaml

            if not path.stem.isdecimal():
                raise ValueError("充值统计快照的用户编号无效")
            payments = Payments(Vault(store))
            for key, data in (yaml.safe_load(path.read_bytes()) or {}).items():
                uid = str(key)
                if not UID.fullmatch(uid) or uid != str(data.get("uid")):
                    raise ValueError("充值统计快照的 UID 不一致")
                months = data["monthData"]
                if (
                    not isinstance(months, list)
                    or not months
                    or any(
                        not re.fullmatch(r"(?:[1-9]|1[0-2])月", str(v["month"]))
                        or not isinstance(v["payNum"], list)
                        or len(v["payNum"]) != 8
                        or not all(type(n) is int and n >= 0 for n in v["payNum"])
                        for v in months
                    )
                ):
                    raise ValueError("充值统计快照的月份或档位计数无效")
                counts["充值统计新增"] += payments.save(
                    owner(path.stem),
                    {"uid": uid, "crystal": int(data["crystal"]), "monthData": months},
                    existing_only_if_absent=True,
                )
        diary_schema(store)
        for game, folder in (("gs", "NoteData"), ("sr", "SR_NoteData")):
            for path in sorted((snapshot / folder).glob("*.json")):
                if not UID.fullmatch(path.stem):
                    continue
                for year, months in json.loads(path.read_bytes()).items():
                    for month, raw in months.items():
                        identity = (account, game, path.stem, int(year), int(month))
                        if (
                            store.first_import("diary", *identity)
                            and not db.execute(
                                "SELECT 1 FROM diaries WHERE account=? AND game=? AND uid=? AND year=? AND month=?",
                                identity,
                            ).fetchone()
                        ):
                            save_diary(store, *identity, raw)
                            counts["月度札记"] += 1
        old = snapshot / "db" / "data.db"
        if old.exists():
            with closing(
                sqlite3.connect(old.resolve().as_uri() + "?mode=ro", uri=True)
            ) as source:
                for qq, raw, linked in source.execute(
                    "SELECT id,games,ltuids FROM Users WHERE type='qq'"
                ):
                    if not str(qq).isdigit():
                        continue
                    identity = owner(str(qq))
                    for game, profile in (json.loads(raw or "{}") or {}).items():
                        if game not in {"gs", "sr", "zzz"}:
                            continue
                        ids = list((profile.get("data") or {}).keys())
                        selected = str(profile.get("uid") or "")
                        preferred = selected or (ids[-1] if ids else "")
                        if preferred:
                            ids = [preferred] + [uid for uid in ids if uid != preferred]
                        for uid in ids:
                            counts["账号绑定"] += store.add_binding(
                                identity, game, str(uid)
                            )
                    if credentials:
                        vault = Vault(store)
                        for aid in str(linked or "").split(","):
                            record = source.execute(
                                "SELECT ck,uids FROM MysUsers WHERE ltuid=?", (aid,)
                            ).fetchone()
                            if not record or not record[0]:
                                continue
                            for game, roles in (
                                json.loads(record[1] or "{}") or {}
                            ).items():
                                if game not in {"gs", "sr", "zzz"}:
                                    continue
                                for entry in roles:
                                    uid = str(
                                        entry.get("uid")
                                        if isinstance(entry, dict)
                                        else entry
                                    )
                                    if not UID.fullmatch(uid):
                                        raise ValueError("旧凭据的角色 UID 无效")
                                    import_credential(
                                        store,
                                        vault,
                                        identity,
                                        game,
                                        uid,
                                        record[0],
                                        counts,
                                    )
        for game, folder in (("gs", "gachaJson"), ("sr", "srJson")):
            archive = snapshot / folder
            for (qq, uid), files in groupby(
                sorted(archive.glob("*/*/*.json")),
                key=lambda path: path.relative_to(archive).parts[:2],
            ):
                if not qq.isdigit() or not UID.fullmatch(uid):
                    raise ValueError("抽卡快照目录中的账号格式异常")
                pools = {}
                character_mtime = 0
                for path in files:
                    rows = json.loads(path.read_bytes())
                    if not isinstance(rows, list):
                        raise ValueError("卡池数据须为数组")
                    if rows:
                        pools.setdefault(path.stem, []).extend(rows)
                        if path.stem == CHARACTER_POOLS[game]:
                            mtime = path.stat().st_mtime_ns
                            if 0 < mtime <= time.time_ns():
                                character_mtime = max(character_mtime, mtime)
                if not pools:
                    continue
                count, added = store.import_pulls(
                    owner(qq), game, {"gachaLog": pools, "uid": uid},
                    character_mtime=character_mtime,
                )
                counts["抽卡读取"] += count
                counts["抽卡新增"] += added
            for path in sorted((snapshot / "PlayerData" / game).glob("*.json")):
                data = json.loads(path.read_bytes())
                if data.get("uid") and str(data["uid"]) != path.stem:
                    raise ValueError("面板快照 UID 不一致")
                avatars = data.get("avatars", {})
                if isinstance(avatars, list):
                    avatars = {str(a["id"]): a for a in avatars}
                if avatars:
                    existing = store.avatars(game, path.stem)
                    new_avatars = {
                        key: avatar
                        for key, avatar in avatars.items()
                        if store.first_import("avatar", game, path.stem, str(key))
                        and str(key) not in existing
                    }
                    if new_avatars:
                        store.save_avatars(game, path.stem, new_avatars)
                        counts["角色面板"] += len(new_avatars)
                    # A retry may backfill metadata for previously imported builds.
                    # A different local build must keep its own saved timestamp.
                    migrate_player_times(
                        store,
                        game,
                        path.stem,
                        data,
                        has_source_avatars=bool(existing or new_avatars)
                        and all(avatars.get(key) == row for key, row in existing.items()),
                    )
                    if existing or new_avatars:
                        store.backfill_player_header(game, path.stem, data)
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument(
        "--account", required=True, help="MaiBot 适配器消息中的 account_id"
    )
    parser.add_argument("--database", type=Path, help="写入目标；省略时在临时库预演")
    parser.add_argument(
        "--group-only",
        metavar="GROUP",
        help="仅迁移指定 QQ 群的词条、排行、群配置和订阅",
    )
    parser.add_argument(
        "--simulation-snapshot", type=Path, help="只含模拟十连计数的 JSON 快照"
    )
    parser.add_argument(
        "--status-snapshot", type=Path, help="只含单机器人的旧端逐日状态计数 JSON"
    )
    parser.add_argument("--rank-snapshot", type=Path, help="只含群排行的 JSON 快照")
    parser.add_argument(
        "--settings-root",
        type=Path,
        help="包含 config 与 plugins/genshin/config 的旧服快照根目录",
    )
    parser.add_argument(
        "--with-credentials",
        action="store_true",
        help="迁移凭据，并修正能与旧版迁移记录及快照匹配的错误区服",
    )
    args = parser.parse_args()
    try:
        validate_group_scope(
            args.group_only,
            credentials=args.with_credentials,
            simulations=args.simulation_snapshot is not None,
            status=args.status_snapshot is not None,
        )
    except ValueError as error:
        parser.error(str(error))
    with tempfile.TemporaryDirectory() as tmp:
        db = args.database or Path(tmp) / "preview.sqlite3"
        counts = migrate(
            args.snapshot,
            args.account,
            Store(db),
            args.with_credentials,
            args.rank_snapshot,
            args.settings_root,
            args.simulation_snapshot,
            args.status_snapshot,
            group_only=args.group_only,
        )
        print(
            "已写入" if args.database else "预演",
            json.dumps(counts, ensure_ascii=False),
        )


if __name__ == "__main__":
    main()
