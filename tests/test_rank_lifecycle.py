"""Verify that rank changes affect only the intended live board."""

import asyncio
import json
import sqlite3
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from yunzai.rankings import Rankings
from yunzai.store import Store
from yunzai.transport import Target


class RankLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / "rank.sqlite")
        self.rank = Rankings(self.store)
        self.target = Target("qq", "90001", "90002", "77777", "test", "")
        self.group = (self.target.account, self.target.group)
        self.service = SimpleNamespace(calc=AsyncMock())

    def saved(self, uid: str, game: str, *chars: int) -> None:
        self.store.save_avatars(
            game, uid, {str(char): {"id": char, "level": 90} for char in chars}
        )

    def rows(self, table: str) -> list[tuple]:
        with self.store.connection() as db:
            return db.execute(f"SELECT * FROM {table} ORDER BY 1,2,3,4").fetchall()

    async def test_old_calculation_cannot_overwrite_newer_rank_cache(self):
        uid, role = "100000099", "10000042"
        self.saved(uid, "gs", int(role))
        self.rank.observe(self.target, "gs", uid, [role])
        started, release = asyncio.Event(), asyncio.Event()

        async def calculate(operation, *, game, teamCalc, batch):
            self.assertEqual((operation, game, teamCalc), ("rankRows", "gs", False))
            level = batch[0]["avatar"]["level"]
            if level == 90:
                started.set()
                await release.wait()
            return [{"uid": uid, "id": role, "values": {"mark": level}}]

        self.service.calc.side_effect = calculate
        self.service.team_calc = lambda: False

        async def metrics():
            return await self.rank.metrics(
                self.service, "gs", self.rank.members(self.group, "gs")
            )

        old = asyncio.create_task(metrics())
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            self.store.save_avatars("gs", uid, {role: {"id": int(role), "level": 91}})
            self.assertEqual((await metrics())[0]["values"]["mark"], 91)
        finally:
            release.set()
        self.assertEqual((await old)[0]["values"]["mark"], 90)
        cached = json.loads(self.rows("rank_cache")[0][-1])
        self.assertEqual(cached["solo"]["values"]["mark"], 91)
        self.assertEqual((await metrics())[0]["values"]["mark"], 91)
        self.assertEqual(self.service.calc.await_count, 2)

    async def test_refresh_replaces_departed_members_and_preserves_other_scopes(self):
        current, departed, legacy, ambiguous, other_bot = (
            "100000011",
            "100000012",
            "100000013",
            "100000014",
            "100000015",
        )
        for uid in (current, departed, legacy, ambiguous, other_bot):
            self.saved(uid, "gs", 10000042)
        sibling = replace(self.target, group="77778")
        remote = replace(self.target, account="90099")
        self.store.bind(self.target.owner, "gs", current)
        self.store.bind(replace(self.target, user="90003").owner, "gs", departed)
        self.store.bind(remote.owner, "gs", other_bot)
        self.rank.record_uid_owner(self.target, legacy)
        self.rank.record_uid_owner(self.target, ambiguous)
        self.saved(ambiguous, "sr", 1410)
        for target, game, uid, char in (
            (self.target, "gs", departed, 10000042),
            (self.target, "sr", ambiguous, 1410),
            (sibling, "gs", departed, 10000042),
            (remote, "gs", other_bot, 10000042),
        ):
            self.rank.observe(target, game, uid, [char])
        await self.rank.query(
            self.service, self.target, "sr", "关闭全部排行", False, True
        )
        configured = self.rows("rank_groups")
        refresh_thread = []
        refresh = self.rank.refresh

        def track_thread(*args):
            refresh_thread.append(threading.get_ident())
            return refresh(*args)

        with patch.object(self.rank, "refresh", side_effect=track_thread):
            message = await self.rank.query(
                self.service,
                self.target,
                "gs",
                "刷新全部排行",
                False,
                True,
                group_members={self.target.user},
            )
        self.assertEqual(len(refresh_thread), 1)
        self.assertNotEqual(refresh_thread[0], threading.get_ident())
        self.assertIn("共刷新2个UID", message)
        self.assertEqual(self.rows("rank_groups"), configured)
        self.assertEqual(
            set(self.rows("rank_users")),
            {
                (*self.group, "gs", current),
                (*self.group, "gs", legacy),
                (*self.group, "sr", ambiguous),
                (sibling.account, sibling.group, "gs", departed),
                (remote.account, remote.group, "gs", other_bot),
            },
        )
        self.assertEqual(len(self.rows("rank_members")), 5)
        self.assertIn(
            (self.target.account, current, self.target.user, 0),
            {row[:4] for row in self.rows("rank_uid_owners")},
        )

    async def test_member_fetch_and_write_failures_leave_old_board_intact(self):
        current, previous = "100000021", "100000022"
        self.saved(current, "gs", 10000042)
        self.saved(previous, "gs", 10000042)
        self.store.bind(self.target.owner, "gs", current)
        self.rank.observe(self.target, "gs", previous, [10000042])
        before = self.rows("rank_members")
        for members in (None, set(), {"invalid"}):
            reply = await self.rank.query(
                self.service,
                self.target,
                "gs",
                "刷新排行",
                True,
                False,
                group_members=members,
            )
            self.assertIn("未能获取群成员", reply)
            self.assertEqual(self.rows("rank_members"), before)
        with self.store.connection(True) as db:
            db.execute(
                """CREATE TRIGGER reject_rebuild BEFORE INSERT ON rank_members
                BEGIN SELECT RAISE(ABORT,'fixture failure'); END"""
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.rank.refresh(self.target, "gs", {self.target.user})
        self.assertEqual(self.rows("rank_members"), before)
        self.assertEqual(self.rows("rank_users"), [(*self.group, "gs", previous)])
        self.assertEqual(self.rows("rank_uid_owners"), [])
        with self.store.connection(True) as db:
            db.execute("DROP TRIGGER reject_rebuild")
        self.assertIn("共刷新0个UID", self.rank.refresh(self.target, "gs", {"90007"}))
        self.assertEqual(self.rows("rank_members"), [])
        self.assertEqual(self.rows("rank_users"), [])

    async def test_refresh_backfills_only_live_bindings_and_prioritizes_credentials(
        self,
    ):
        ordinary, credential, other_game, other_bot, outside = (
            "100000041",
            "100000042",
            "100000043",
            "100000044",
            "100000045",
        )
        member = replace(self.target, user="90003")
        stranger = replace(self.target, user="90004")
        remote = replace(self.target, account="90099")
        self.store.bind(self.target.owner, "gs", ordinary)
        self.store.bind(self.target.owner, "gs", credential)
        self.store.bind(self.target.owner, "sr", other_game)
        self.store.bind(remote.owner, "gs", other_bot)
        self.store.bind(stranger.owner, "gs", outside)
        self.rank.record_uid_owner(stranger, ordinary)
        self.rank.record_uid_owner(stranger, credential)
        self.rank.record_uid_owner(remote, ordinary)
        with self.store.connection(True) as db:
            db.execute(
                "INSERT INTO accounts VALUES(?,?,?,?,?)",
                (member.owner, "gs", credential, "cn", b"fixture"),
            )
        for uid in (ordinary, credential, other_game, other_bot, outside):
            self.saved(uid, "gs", 10000042)

        result = self.rank.refresh(self.target, "gs", {self.target.user, member.user})
        self.assertIn("共刷新2个UID", result)
        self.assertEqual(
            {row[:4] for row in self.rows("rank_uid_owners")},
            {
                (self.target.account, ordinary, stranger.user, 0),
                (self.target.account, credential, member.user, 1),
                (remote.account, ordinary, remote.user, 0),
            },
        )
        self.assertEqual(
            [row[3] for row in self.rows("rank_users")], [ordinary, credential]
        )

    async def test_owner_resets_only_the_requested_board_and_preserves_other_games(
        self,
    ):
        uid = "100000031"
        self.saved(uid, "gs", 10000042)
        self.saved(uid, "sr", 8001, 8002, 8003)
        self.rank.observe(self.target, "gs", uid, [10000042])
        self.rank.observe(self.target, "sr", uid, [8001, 8002, 8003])
        await self.rank.query(
            self.service, self.target, "gs", "关闭全部排行", False, True
        )
        self.service.calc.return_value = {"game": "sr", "id": 8002, "name": "星·毁灭"}
        denied = await self.rank.query(
            self.service, self.target, "sr", "重置星·毁灭排行", False, True
        )
        self.assertIn("只有", denied)
        wrong_game = await self.rank.query(
            self.service, self.target, "gs", "重置星·毁灭排行", True, False
        )
        self.assertIn("不存在", wrong_game)
        await self.rank.query(
            self.service, self.target, "sr", "重置星·毁灭排行", True, False
        )
        self.assertEqual(
            set(self.rows("rank_members")),
            {(*self.group, "gs", uid, "10000042"), (*self.group, "sr", uid, "8003")},
        )
        self.assertEqual(self.rows("rank_groups")[0][2], 0)
        self.service.calc.return_value = None
        all_groups = await self.rank.query(
            self.service, self.target, "sr", "重置全部群排行", True, False
        )
        self.assertIn("不存在", all_groups)
        await self.rank.query(self.service, self.target, "sr", "重置排行", True, False)
        self.assertEqual(self.rows("rank_users"), [(*self.group, "gs", uid)])
        self.assertEqual(self.rows("rank_groups")[0][2], 1)

    async def test_denied_management_does_not_create_a_configuration(self):
        message = await self.rank.query(
            self.service, self.target, "gs", "关闭排行", False, False
        )
        self.assertIn("只有", message)
        self.assertEqual(self.rows("rank_groups"), [])
