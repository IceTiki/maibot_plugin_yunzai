import asyncio
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from yunzai.game import Game, Target
from yunzai.store import Store


class RosterTalentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.game = Game(Store(Path(temp.name) / "profile.db"))
        self.target = Target("qq", "bot", "12345", "", "private", "private")
        self.uid = "100000001"
        self.role_id = "10000042"
        self.game.store.bind(self.target.owner, "gs", self.uid)

    async def test_own_statistics_refresh_once_and_render_saved_official_talents(self):
        old = time.time_ns() // 1_000_000 - 3_700_000
        gear = {"name": "样本武器", "level": 80}
        row = {
            "id": int(self.role_id),
            "level": 80,
            "promote": 6,
            "weapon": gear,
            "talent": {"a": 2, "e": 2, "q": 2},
            "_talent": old,
        }
        self.game.store.save_avatars("gs", self.uid, {self.role_id: row})
        calculator = {
            "skill_list": [
                {"id": n, "max_level": 10, "level_current": n + 3} for n in (1, 2, 3)
            ],
        }
        client = SimpleNamespace(request_calculator=AsyncMock(return_value=calculator))
        rules = {
            "initial": [10000042],
            "invite": [10000003],
            "elements": ["electro"],
            "bosses": [],
        }
        with (
            patch.object(self.game.vault, "uids", return_value=[self.uid]),
            patch.object(self.game.vault, "client", return_value=client) as vault,
            patch.object(
                self.game,
                "recent_roster",
                new=AsyncMock(
                    return_value={self.role_id: {**row, "weapon": {}, "level": 90}}
                ),
            ),
            patch(f"{Game.__module__}.theater.season", return_value=rules),
        ):
            for command, mode in (
                ("练度统计", "stats"),
                ("天赋统计", "talentStats"),
                ("202407剧诗练度统计", "stats"),
            ):
                view = await self.game.profile(self.target, "gs", command)
                visible = view.values["avatars"][self.role_id]
                self.assertEqual(view.mode, mode)
                self.assertEqual(visible["weapon"], gear)
                self.assertEqual(visible["level"], 90)
                self.assertEqual(visible["talent"], {"a": 4, "e": 5, "q": 6})
            client.request_calculator.assert_awaited_once_with(
                "sync/avatar/detail",
                method="GET",
                params={
                    "uid": self.uid,
                    "region": "cn_gf01",
                    "avatar_id": int(self.role_id),
                },
            )
            vault.assert_called_once_with(self.target.owner, "gs", self.uid)
        self.assertEqual(
            self.game.store.avatars("gs", self.uid)[self.role_id]["weapon"], gear
        )

    async def test_proxy_and_unowned_uid_use_public_cache_without_private_calls(self):
        proxy = replace(self.target, data_user="98765")
        self.game.store.save_avatars(
            "gs", self.uid, {self.role_id: {"id": int(self.role_id), "level": 80}}
        )
        with (
            patch.object(self.game.vault, "uids", return_value=[]) as uids,
            patch.object(self.game.vault, "client") as vault,
            patch.object(self.game, "recent_roster", new_callable=AsyncMock) as recent,
        ):
            for target in (proxy, self.target):
                view = await self.game.profile(target, "gs", f"练度统计{self.uid}")
                self.assertEqual(view.mode, "stats")
            uids.assert_called_once_with(self.target.owner, "gs")
            vault.assert_not_called()
            recent.assert_not_awaited()

    async def test_maxed_role_and_plain_roster_do_not_fetch_calculator(self):
        row = {
            "id": int(self.role_id),
            "promote": 6,
            "talent": dict.fromkeys("aeq", 10),
        }
        self.game.store.save_avatars("gs", self.uid, {self.role_id: row})
        client = SimpleNamespace(
            default_game=None,
            request_game_record=AsyncMock(return_value={}),
            request_calculator=AsyncMock(),
        )
        with (
            patch.object(self.game.vault, "uids", return_value=[self.uid]),
            patch.object(self.game.vault, "client", return_value=client) as vault,
            patch.object(self.game, "recent_roster", new=AsyncMock(return_value={})),
        ):
            await self.game.profile(self.target, "gs", "练度统计")
            vault.assert_not_called()
            await self.game.profile(self.target, "gs", "喵喵角色")
            client.request_game_record.assert_awaited_once()
            client.request_calculator.assert_not_awaited()

    async def test_starrail_updates_all_four_traces_and_reuses_the_cache(self):
        uid, role_id = "600000001", "1410"
        self.game.store.bind(self.target.owner, "sr", uid)
        row = {"id": int(role_id), "level": 80, "promote": 6}
        self.game.store.save_avatars("sr", uid, {role_id: row})
        response = {
            "skills": [
                {"point_id": str(n), "anchor": f"Point0{n}", "cur_level": n + 2}
                for n in (1, 2, 3, 4)
            ],
        }
        client = SimpleNamespace(
            region=SimpleNamespace(value="os"), request=AsyncMock(return_value=response)
        )
        with (
            patch.object(self.game.vault, "uids", return_value=[uid]),
            patch.object(self.game.vault, "client", return_value=client),
            patch.object(
                self.game, "recent_roster", new=AsyncMock(return_value={role_id: row})
            ),
        ):
            for command in ("练度统计", "技能统计"):
                view = await self.game.profile(self.target, "sr", command)
                self.assertEqual(
                    view.values["avatars"][role_id]["talent"],
                    {"a": 3, "e": 4, "q": 5, "t": 6},
                )
        client.request.assert_awaited_once()
        self.assertEqual(client.request.await_args.kwargs["params"]["uid"], uid)


class RosterTalentEntryTests(unittest.IsolatedAsyncioTestCase):
    async def test_skill_statistics_are_accepted_before_the_official_fetch_finishes(
        self,
    ):
        from test_core import EntryTests

        await EntryTests.asyncSetUp(self)
        started = asyncio.Event()
        complete = asyncio.Event()

        async def slow_profile(*_args, **_kwargs):
            started.set()
            await complete.wait()
            return "合成结果"

        with patch.object(self.plugin.game, "profile", side_effect=slow_profile):
            try:
                handled = await asyncio.wait_for(
                    self.plugin.profile_command(text="#天赋统计", **self.event),
                    timeout=2,
                )
                self.assertTrue(handled[0])
                await asyncio.wait_for(started.wait(), timeout=2)
                self.ctx.send.text.assert_not_awaited()
            finally:
                complete.set()
            await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertEqual(self.ctx.send.text.await_args.args[0], "合成结果")
