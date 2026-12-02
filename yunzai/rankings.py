"""Group-local rank membership, settings, and profile queries."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from .media import MiaoView, ROOT
from .store import Store
from .transport import Target

RANK = r"(?:(?:重置|重设|刷新|更新|重新加载|开启|打开|启用|关闭|禁用)?(?:群内|群|全部)?.{0,24}(?:排行|排名)榜?|(?:群内|群)?(?:排名|排行)?(?:最强|最高分|最高|最牛|第一|极限)+.{1,26})"
REFRESH_RANK = r"(?:刷新|更新|重新加载)(?:群内|群|全部)*(?:排名|排行)"
MANAGE_RANK = r"(开启|打开|启用|关闭|禁用)(?:群内|群|全部)*(?:排名|排行)"
RESET_RANK = r"(重置|重设)(.*?)(?:排名|排行)"
MODE_TERMS = r"群内|圣遗物|遗器|ACE|最高分|最强|最高|最牛|第一|极限|加权有效|双暴|双爆|词条|评分|伤害|面板|面版|详情|排名|排行|群|榜"
PRESET_UID = "100000000"


def rank_query_kind(cmd: str) -> str | None:
    """Choose a board before a strongest panel or preset, as in ProfileRank."""
    if not re.fullmatch(RANK, cmd) or any(
        re.fullmatch(pattern, cmd) for pattern in (REFRESH_RANK, MANAGE_RANK, RESET_RANK)
    ):
        return None
    if re.search(r"排名|排行|列表", cmd):
        return "list"
    if re.search(r"最强|最高分|最高|最多|最牛|第一", cmd):
        return "detail"
    if "极限" in cmd:
        return "super"
    return None


def rank_query_name(cmd: str) -> str:
    """Extract a character name or the empty name of an all-character board."""
    return re.sub(MODE_TERMS + r"|最多|全部", "", cmd).strip()


def rank_title(game: str, char: dict | None, metric: str) -> str:
    prefix = "#" if game == "gs" else "*"
    if char is None:
        return prefix + ("最高分排行" if metric == "mark" else "最强排行")
    name = char["name"]
    char_id = str(char["id"])
    if game == "sr" and char_id.isdigit() and 8001 <= int(char_id) <= 8018:
        name = re.sub(r"^[星穹]·", "开拓者·", name)
    suffix = {
        "mark": "圣遗物评分" if game == "gs" else "遗器评分",
        "crit": "双爆副词条",
        "valid": "加权有效词条",
    }.get(metric, "")
    return f"{prefix}{name}{suffix}排行"


LIMIT_LABELS = {
    1: "无限制",
    2: "绑定有CK的用户",
    3: "绑定CK，或列表有16个角色数据",
    4: "绑定CK，或列表有安柏&凯亚&丽莎",
    5: "绑定CK，或列表有16个角色数据且包含安柏&凯亚&丽莎",
}


class Rankings:
    def __init__(self, store: Store, *, upgrade_legacy: bool = True):
        self.store = store
        self.entry_limit = lambda: 1
        with store.connection(True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS rank_groups(account TEXT,grp TEXT,
                enabled INTEGER DEFAULT 1,started INTEGER,PRIMARY KEY(account,grp))"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS rank_users(account TEXT,grp TEXT,game TEXT,
                uid TEXT,PRIMARY KEY(account,grp,game,uid))"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS rank_members(account TEXT,grp TEXT,game TEXT,
                uid TEXT,id TEXT,PRIMARY KEY(account,grp,game,uid,id))"""
            )

            db.execute(
                """CREATE TABLE IF NOT EXISTS rank_cache(game TEXT,uid TEXT,id TEXT,
                digest TEXT,computed TEXT,PRIMARY KEY(game,uid,id))"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS rank_uid_owners(account TEXT,uid TEXT,
                qq TEXT,credential_rank INTEGER NOT NULL DEFAULT 0,expires INTEGER,
                PRIMARY KEY(account,uid))"""
            )
            if not upgrade_legacy:
                return
            owner_columns = {row[1] for row in db.execute("PRAGMA table_info(rank_uid_owners)")}
            if "credential_rank" not in owner_columns:
                db.execute("ALTER TABLE rank_uid_owners ADD COLUMN credential_rank INTEGER NOT NULL DEFAULT 0")
            if "expires" not in owner_columns:
                db.execute("ALTER TABLE rank_uid_owners ADD COLUMN expires INTEGER")
            # Upgrade the first development schema. Keep historical values intact and
            # rebuild metrics from the character snapshot under the current rules.
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='scores'"
            ).fetchone():
                db.execute(
                    """INSERT OR IGNORE INTO rank_users
                    SELECT account,grp,game,uid FROM scores"""
                )
                db.execute(
                    """INSERT OR IGNORE INTO rank_groups
                    SELECT account,grp,1,? FROM scores""",
                    (int(time.time()),),
                )
                db.execute(
                    """INSERT OR IGNORE INTO rank_members
                    SELECT s.account,s.grp,s.game,s.uid,a.id FROM scores s JOIN avatars a
                    ON s.game=a.game AND s.uid=a.uid AND (a.id=s.character OR
                    json_extract(a.data,'$.name')=s.character)"""
                )
                db.execute("ALTER TABLE scores RENAME TO scores_legacy")

    def qualified(self, account: str, game: str, uids: set[str]) -> set[str]:
        """Evaluate saved builds and account-scoped credential ownership in one query."""
        valid = {uid for uid in uids if uid.isdecimal() and int(uid) >= 100000006}
        rule = self.entry_limit()
        if rule == 1 or not valid:
            return valid
        wanted = json.dumps(sorted(valid))
        with self.store.connection() as db:
            known = {
                row[0]
                for row in db.execute(
                    """SELECT DISTINCT uid FROM accounts WHERE game=? AND uid IN (SELECT value FROM json_each(?))
                   AND json_extract(CASE WHEN json_valid(owner) THEN owner END, '$[1]')=?
                   UNION SELECT uid FROM rank_uid_owners WHERE account=? AND credential_rank=1
                   AND (expires IS NULL OR expires>?) AND uid IN (SELECT value FROM json_each(?))""",
                    (game, wanted, account, account, int(time.time()), wanted),
                )
            }
            if rule == 2:
                return known
            for uid, count, starters in db.execute(
                """SELECT uid, count(*), sum(id IN ('10000006','10000015','10000021'))
                   FROM avatars WHERE game=? AND uid IN (SELECT value FROM json_each(?))
                   AND (CAST(json_extract(data,'$.level') AS INTEGER)>1 OR
                        coalesce(json_extract(data,'$.weapon.name'),'')!='') GROUP BY uid""",
                (game, wanted),
            ):
                if (rule not in (3, 5) or count >= 16) and (
                    rule not in (4, 5) or starters >= 3
                ):
                    known.add(uid)
        return known

    def members(self, group: tuple[str, str], game: str, char_id: str = "") -> list:
        """Read snapshots and cached metrics for one group's leaderboard."""
        with self.store.connection() as db:
            rows = db.execute(
                """SELECT r.uid,r.id,a.data,c.digest,c.computed FROM rank_members r
                JOIN avatars a ON a.uid=r.uid AND a.game=r.game AND a.id=r.id
                LEFT JOIN rank_cache c ON c.game=r.game AND c.uid=r.uid AND c.id=r.id
                WHERE r.account=? AND r.grp=? AND r.game=?
                AND (?='' OR r.id=? OR (?='sr' AND CAST(r.id AS INTEGER)
                BETWEEN 8001 AND 8018 AND (CAST(r.id AS INTEGER)-1)/2=(CAST(? AS INTEGER)-1)/2))
                ORDER BY r.uid,r.id""",
                (*group, game, char_id, char_id, game, char_id),
            ).fetchall()

        allowed = self.qualified(group[0], game, {row[0] for row in rows})
        return [row for row in rows if row[0] in allowed]

    @staticmethod
    def character_key(game: str, char_id: str) -> str:
        """Share a ranking between the two Trailblazers of the same path."""
        if game == "sr" and char_id.isdigit() and 8001 <= int(char_id) <= 8018:
            return str((int(char_id) - 1) // 2 * 2 + 1)
        return char_id

    async def badges(
        self,
        service: Any,
        target: Target,
        game: str,
        uid: str,
        ids: set[str],
        limit: int,
    ) -> dict:
        """Choose the better score or damage placement for each displayed character."""
        if not target.group:
            return {}
        group = (target.account, target.group)
        with self.store.connection() as db:
            cfg = db.execute(
                "SELECT enabled,started FROM rank_groups WHERE account=? AND grp=?",
                group,
            ).fetchone()
        if not cfg or not cfg[0]:
            return {}
        wanted = {self.character_key(game, char_id): char_id for char_id in ids}
        members = [
            row
            for row in self.members(group, game)
            if self.character_key(game, row[1]) in wanted
        ]
        rows = await self.metrics(service, game, members)
        scores = {}
        for row in rows:
            key = self.character_key(game, row["id"])
            for metric in ("mark", "damage"):
                value = row["values"].get(metric)
                if value:
                    board = scores.setdefault((key, metric), {})
                    board[row["uid"]] = max(value, board.get(row["uid"], value))
        badges = {}
        for (key, metric), board in scores.items():
            if uid not in board:
                continue
            place = 1 + sum(
                (value, rival) > (board[uid], uid) for rival, value in board.items()
            )
            current = badges.get(wanted[key])
            if not current or (place, metric != "damage") < (
                current["rank"],
                current["rankType"] != "dmg",
            ):
                badges[wanted[key]] = {
                    "rank": place,
                    "rankType": "dmg" if metric == "damage" else "mark",
                }
        stamp = datetime.fromtimestamp(cfg[1], timezone(timedelta(hours=8))).strftime(
            "%m-%d %H:%M"
        )
        return {
            "ranks": badges,
            "groupRank": True,
            "allowRank": bool(self.qualified(target.account, game, {uid})),
            "rankCfg": {
                "time": stamp,
                "number": limit,
                "limitTxt": LIMIT_LABELS[self.entry_limit()],
            },
        }

    async def metrics(self, service: Any, game: str, members: list) -> list[dict]:
        """Cache solo and team metrics independently for each serialized build."""
        team_calc = service.team_calc()
        mode = "team" if team_calc else "solo"
        candidates = []
        pending = []
        for uid, char_id, snapshot, cached_digest, computed in members:
            digest = hashlib.sha256(("01c3e7a-rank3:" + snapshot).encode()).hexdigest()
            avatar = json.loads(snapshot)
            cached = (
                json.loads(computed).get(mode)
                if computed is not None and digest == cached_digest
                else None
            )
            if cached is None:
                pending.append((uid, char_id, avatar, digest, snapshot))
            elif cached.get("values"):
                candidates.append({**cached, "avatar": avatar})
        for index in range(0, len(pending), 20):
            batch = pending[index : index + 20]
            results = await service.calc(
                "rankRows",
                game=game,
                teamCalc=team_calc,
                batch=[{"uid": uid, "avatar": avatar} for uid, _, avatar, _, _ in batch],
            )
            by_key = {(r["uid"], r["id"]): r for r in results}
            with self.store.connection(True) as db:
                for uid, char_id, avatar, digest, snapshot in batch:
                    data = by_key.get((uid, char_id), {})
                    db.execute(
                        """INSERT INTO rank_cache
                        SELECT ?,?,?,?,? WHERE EXISTS (
                            SELECT 1 FROM avatars WHERE game=? AND uid=? AND id=? AND data=?
                        )
                        ON CONFLICT(game,uid,id) DO UPDATE SET digest=excluded.digest,
                        computed=CASE WHEN rank_cache.digest=excluded.digest
                            THEN json_patch(rank_cache.computed, excluded.computed)
                            ELSE excluded.computed END""",
                        (
                            game,
                            uid,
                            char_id,
                            digest,
                            json.dumps({mode: data}, ensure_ascii=False),
                            game,
                            uid,
                            char_id,
                            snapshot,
                        ),
                    )
                    if data.get("values"):
                        candidates.append({**data, "avatar": avatar})
        return candidates

    def record_uid_owner(self, target: Target, uid: str, credential_rank: bool = False) -> None:
        """Remember who queried the showcase list, as in ProfileRank.setUidInfo."""
        with self.store.connection(True) as db:
            self._upsert_uid_owners(
                db,
                target.account,
                [(uid, target.data_user or target.user, int(credential_rank))],
                int(time.time()),
            )

    @staticmethod
    def _upsert_uid_owners(
        db: sqlite3.Connection,
        account: str,
        owners: list[tuple[str, str, int]],
        now: int,
    ) -> None:
        db.executemany(
            "DELETE FROM rank_uid_owners WHERE account=? AND uid=? AND expires<=?",
            [(account, uid, now) for uid, _, _ in owners],
        )
        db.executemany(
            """INSERT INTO rank_uid_owners(account,uid,qq,credential_rank,expires) VALUES(?,?,?,?,?)
            ON CONFLICT(account,uid) DO UPDATE SET
            qq=CASE WHEN excluded.credential_rank OR rank_uid_owners.credential_rank
                    THEN excluded.qq ELSE rank_uid_owners.qq END,
            credential_rank=max(credential_rank,excluded.credential_rank),
            expires=excluded.expires""",
            [
                (account, uid, qq, credential_rank, now + 365 * 86400)
                for uid, qq, credential_rank in owners
            ],
        )

    def refresh(self, target: Target, game: str, members: set[str]) -> str:
        """Replace only the current game's board after obtaining the live roster."""
        if not target.group or game not in {"gs", "sr"}:
            return "请在群中查询排行"
        if not members or any(
            not isinstance(qq, str) or not re.fullmatch(r"[1-9][0-9]*", qq)
            for qq in members
        ):
            return "未能获取群成员列表，请稍后重试"
        scope = (target.account, target.group, game)
        owners = json.dumps(
            [
                json.dumps(["qq", target.account, qq], separators=(",", ":"))
                for qq in members
            ]
        )
        with self.store.connection(True) as db:
            now = int(time.time())
            current: dict[str, tuple[str, str, int]] = {}
            for uid, qq, credential_rank in db.execute(
                """SELECT uid,json_extract(owner,'$[2]') AS qq,0 AS credential_rank
                FROM bindings WHERE game=? AND owner IN (SELECT value FROM json_each(?))
                UNION SELECT uid,json_extract(owner,'$[2]'),1
                FROM accounts WHERE game=? AND owner IN (SELECT value FROM json_each(?))
                ORDER BY credential_rank DESC, qq""",
                (game, owners, game, owners),
            ):
                current.setdefault(uid, (uid, qq, credential_rank))
            candidates = set(current) | {
                uid
                for (uid,) in db.execute(
                    """SELECT o.uid FROM rank_uid_owners o
                    WHERE o.account=? AND (o.expires IS NULL OR o.expires>?)
                    AND o.qq IN (SELECT value FROM json_each(?))
                    AND NOT EXISTS (
                        SELECT 1 FROM avatars a WHERE a.uid=o.uid AND a.game<>?
                    )""",
                    (
                        target.account,
                        now,
                        json.dumps(sorted(members)),
                        game,
                    ),
                )
            }
            eligible = self.qualified(target.account, game, candidates)
            self._upsert_uid_owners(db, target.account, list(current.values()), now)
            db.execute(
                "INSERT OR IGNORE INTO rank_groups VALUES(?,?,1,?)",
                (target.account, target.group, now),
            )
            db.execute(
                "DELETE FROM rank_members WHERE account=? AND grp=? AND game=?", scope
            )
            db.execute(
                "DELETE FROM rank_users WHERE account=? AND grp=? AND game=?", scope
            )
            db.executemany(
                "INSERT OR IGNORE INTO rank_users VALUES(?,?,?,?)",
                [(*scope, uid) for uid in eligible],
            )
            db.execute(
                """INSERT OR IGNORE INTO rank_members SELECT ?,?,?,uid,id FROM avatars
                WHERE game=? AND uid IN (SELECT value FROM json_each(?))
                AND (CAST(json_extract(data,'$.level') AS INTEGER)>1 OR
                     coalesce(json_extract(data,'$.weapon.name'),'')!='')""",
                (*scope, game, json.dumps(sorted(eligible))),
            )
        return f"本群排名已刷新，共刷新{len(eligible)}个UID数据..."

    def observe(self, target: Target, game: str, uid: str, ids) -> None:
        """Enroll the profiles displayed in this group under the current group setting."""
        if not target.group or not self.qualified(target.account, game, {uid}):
            return
        group = (target.account, target.group)
        with self.store.connection(True) as db:
            db.execute(
                "INSERT OR IGNORE INTO rank_groups VALUES(?,?,1,?)",
                (*group, int(time.time())),
            )
            if not db.execute(
                "SELECT enabled FROM rank_groups WHERE account=? AND grp=?", group
            ).fetchone()[0]:
                return
            db.execute(
                "INSERT OR IGNORE INTO rank_users VALUES(?,?,?,?)", (*group, game, uid)
            )
            db.executemany(
                "INSERT OR IGNORE INTO rank_members VALUES(?,?,?,?,?)",
                [(*group, game, uid, str(char_id)) for char_id in ids],
            )

    async def query(
        self,
        service: Any,
        target: Target,
        game: str,
        cmd: str,
        owner: bool,
        moderator: bool,
        limit: int = 15,
        *,
        enabled_globally: bool = True,
        group_members: set[str] | None = None,
    ):
        kind = rank_query_kind(cmd)
        group = (target.account, target.group)
        if not target.group and kind != "super":
            return "请在群中查询排行"
        mode = "damage"
        if re.search("分|圣遗物|遗器|ACE", cmd):
            mode = "mark"
        if "词条" in cmd:
            mode = "valid"
        if re.search("双[暴爆]", cmd):
            mode = "crit"
        manage = re.fullmatch(MANAGE_RANK, cmd)
        reset = re.fullmatch(RESET_RANK, cmd)
        refresh = re.fullmatch(REFRESH_RANK, cmd)
        if (manage or reset or refresh) and game not in {"gs", "sr"}:
            return None
        if refresh:
            if not (moderator or owner):
                return "只有主人及群管理员可刷新排名..."
            if not group_members:
                return "未能获取群成员列表，请稍后重试"
            return await asyncio.to_thread(self.refresh, target, game, group_members)
        if reset and not owner:
            return "只有管理员可重置排名"
        status = bool(manage and manage[1] in {"开启", "打开", "启用"})
        if manage and not (moderator or owner):
            label = "启用" if status else "禁用"
            return f"只有主人及群管理员可{label}排名..."
        query = reset[2] if reset else cmd
        name = rank_query_name(query) if kind else "" if manage else re.sub(MODE_TERMS, "", query).strip()
        char = await service.calc(
            "lookup", game=game, name=name, aliases=self.store.character_aliases(target.account)
        ) if name else None
        if name and (not char or (reset and char["game"] != game)):
            if reset:
                return f"重置排名失败，角色：{name}不存在"
            return None
        if char:
            game = char["game"]
        char_id = str(char["id"]) if char else ""
        board_id = self.character_key(game, char_id)
        if kind == "super":
            if not char:
                return None
            return await self.preset_view(service, target, game, char)
        if kind == "detail" and not char:
            return None
        with self.store.connection(True) as db:
            db.execute(
                "INSERT OR IGNORE INTO rank_groups VALUES(?,?,1,?)",
                (*group, int(time.time())),
            )
            enabled, started = db.execute(
                "SELECT enabled,started FROM rank_groups WHERE account=? AND grp=?",
                group,
            ).fetchone()
            if reset or manage:
                if reset:
                    db.execute(
                        """DELETE FROM rank_members WHERE account=? AND grp=? AND game=?
                        AND (?='' OR id=? OR (?='sr' AND CAST(id AS INTEGER)
                        BETWEEN 8001 AND 8018 AND (CAST(id AS INTEGER)-1)/2=(CAST(? AS INTEGER)-1)/2))""",
                        (*group, game, board_id, board_id, game, board_id),
                    )
                    if not char_id:
                        db.execute(
                            "DELETE FROM rank_users WHERE account=? AND grp=? AND game=?",
                            (*group, game),
                        )
                        db.execute(
                            "UPDATE rank_groups SET enabled=1,started=? WHERE account=? AND grp=?",
                            (int(time.time()), *group),
                        )
                    label = char["name"] if char else "全部角色"
                    return f"本群{label}排名已重置..."
                db.execute(
                    "UPDATE rank_groups SET enabled=? WHERE account=? AND grp=?",
                    (int(status), *group),
                )
                return (
                    "当前群排名功能已启用...\n如数据有问题可通过【#刷新排名】命令来刷新当前群内排名" if status else "当前群排名功能已禁用..."
                )
            if not enabled_globally:
                return "群面板排名功能已禁用，Bot主人可通过【#喵喵设置】启用..."
            if not enabled:
                return "本群已关闭群排名，群管理员或Bot主人可通过【#启用排名】启用..."
        if mode == "damage" and char:
            directory = ROOT / "engine/runtime/resources" / f"meta-{game}" / "character" / char["name"]
            rules = ["calc.js", "calc_user.js"]
            if service.team_calc():
                rules.append("calc_auto.js")
            if not any((directory / filename).is_file() for filename in rules):
                return f"暂无排名：{char['name']}暂不支持伤害计算，无法进行排名.."
        rows = await self.metrics(service, game, self.members(group, game, board_id))
        candidates = [
            {**row, "value": row["values"][mode]}
            for row in rows
            if row["values"].get(mode)
        ]
        candidates.sort(
            key=lambda row: (row["value"], row["uid"], row["id"]), reverse=True
        )
        if not candidates:
            prefix = "*" if kind == "list" and game == "sr" else "#"
            return f"暂无排名：请通过【{prefix}面板】查看角色面板以更新排名信息..."
        # A Redis sorted set has one member per UID for each character key.
        by_board_uid = {}
        for row in candidates:
            key = self.character_key(game, row["id"])
            by_board_uid.setdefault((key, row["uid"]), row)
        candidates = list(by_board_uid.values())
        if kind == "detail":
            best = candidates[0]
            return self.detail_view(target, game, best["uid"], best["avatar"])
        if not char:
            by_char = {}
            for (key, _), row in by_board_uid.items():
                by_char.setdefault(key, row)
            candidates = list(by_char.values())
        else:
            candidates = candidates[:limit]
        stamp = datetime.fromtimestamp(started, timezone(timedelta(hours=8))).strftime(
            "%m-%d %H:%M"
        )
        return MiaoView(
            "rank",
            {
                "game": game,
                "members": candidates,
                "limitText": LIMIT_LABELS[self.entry_limit()],
                "metric": mode,
                "title": rank_title(game, char, mode),
                "character": char,
                "started": stamp,
                "limit": limit,
            },
        )

    def detail_view(self, target: Target, game: str, uid: str, avatar: dict) -> MiaoView:
        return MiaoView(
            "profile",
            {
                "game": game,
                "uid": uid,
                "avatar": avatar,
                "enemyLv": self.store.enemy_level(target.owner) if game == "gs" else 80,
            },
        )

    async def preset_view(self, service: Any, target: Target, game: str, char: dict):
        char_id = str(char["id"])
        if game == "gs" and char_id in {"10000005", "10000007", "20000000"}:
            preset = self.store.avatars(game, PRESET_UID)
            char_id = next((role for role in ("10000005", "10000007", char_id) if role in preset), char_id)
        elif game == "sr" and char_id.isdigit() and 8001 <= int(char_id) <= 8018 and int(char_id) % 2:
            preset = self.store.avatars(game, PRESET_UID)
            if char_id not in preset:
                char_id = str(int(char_id) + 1)
        avatar = await service.ready_profile(game, PRESET_UID, char_id)
        if not avatar:
            return None
        if char.get("isRelease") is False and not getattr(service, "not_released_data", lambda: False)():
            return "未实装角色面板已禁用..."
        return self.detail_view(target, game, PRESET_UID, avatar)
