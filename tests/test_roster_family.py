import asyncio
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from yunzai.game import Game, Target
from yunzai.store import Store


FIXTURES = Path(__file__).resolve().parent / "fixtures"


class RosterFamilyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.game = Game(Store(Path(temporary.name) / "roster.db"))
        self.target = Target.read(
            {
                "platform": "qq",
                "user_id": "12345",
                "stream_id": "private",
                "message": {"account_id": "bot", "user_info": {"user_id": "12345"}},
            }
        )
        self.gs_uid = "100000001"
        self.sr_uid = "600000001"
        self.game.store.bind(self.target.owner, "gs", self.gs_uid)
        self.game.store.bind(self.target.owner, "sr", self.sr_uid)
        self.keqing = self.load("keqing.json")
        self.hysilens = self.load("hysilens.json")

    @staticmethod
    def load(filename):
        return json.loads((FIXTURES / filename).read_bytes())

    def save(self, game, uid, row):
        self.game.store.save_avatars(game, uid, {str(row["id"]): row})

    async def test_relics_are_local_and_default_to_star_rail(self):
        self.save("gs", self.gs_uid, self.keqing)
        self.save("sr", self.sr_uid, self.hysilens)
        with (
            patch.object(self.game, "recent_roster", new_callable=AsyncMock) as roster,
            patch.object(
                self.game, "refresh_showcase", new_callable=AsyncMock
            ) as refresh,
        ):
            view = await self.game.profile(self.target, "gs", "遗器列表")
            self.assertEqual((view.mode, view.values["game"]), ("artisList", "sr"))
            self.assertEqual(set(view.values["avatars"]), {"1410"})
            build_only = {**self.keqing, "artis": {}, "mysArtis": {}}
            self.save("gs", "100000002", build_only)
            empty = await self.game.profile(self.target, "gs", "圣遗物列表100000002")
            messages = [message async for message in empty]
            self.assertEqual(messages[0], "请先获取角色面板数据后再查看圣遗物列表...")
            self.assertTrue(messages[1].startswith(b"\xff\xd8"))
            roster.assert_not_awaited()
            refresh.assert_not_awaited()

    def test_statistics_keep_complete_cached_equipment_and_select_mode(self):
        self.save("gs", self.gs_uid, self.keqing)
        cid = str(self.keqing["id"])
        view = self.game.collection(
            "gs",
            self.gs_uid,
            "五星列表",
            {
                cid: {
                    "id": int(cid),
                    "level": 90,
                    "artis": {},
                    "weapon": {},
                    "talent": {"e": 6},
                }
            },
        )
        result = view.values["avatars"][cid]
        self.assertEqual(
            (view.mode, view.values["star"], result["level"]), ("stats", 5, 90)
        )
        for key in ("artis", "weapon"):
            self.assertEqual(result[key], self.keqing[key])
        self.assertEqual(result["talent"], {**self.keqing["talent"], "e": 6})
        self.assertEqual(
            self.game.collection("gs", self.gs_uid, "五星角色").mode, "roster"
        )
        self.assertEqual(self.game.store.avatars("gs", self.gs_uid)[cid], self.keqing)

    async def test_deletion_checks_authority_and_clears_only_selected_cache(self):
        self.save("gs", self.gs_uid, self.keqing)
        self.save("sr", self.sr_uid, self.hysilens)
        for owner, game, uid in (
            (self.target.owner, "gs", self.gs_uid),
            ("qq:bot:someone-else", "gs", self.gs_uid),
            (self.target.owner, "sr", self.sr_uid),
        ):
            self.game.rosters[owner, game, uid] = (60.0, {})
            self.game.showcase_cooldowns[game, uid] = ("0", 60.0)
        command = f"删除面板{self.gs_uid}"
        self.assertIn("仅允许", await self.game.profile(self.target, "gs", command))
        self.assertTrue(self.game.store.avatars("gs", self.gs_uid))
        self.assertIn(
            "本地数据已删除",
            await self.game.profile(self.target, "gs", command, admin=True),
        )
        self.assertEqual(self.game.store.avatars("gs", self.gs_uid), {})
        self.assertTrue(self.game.store.avatars("sr", self.sr_uid))
        self.assertEqual(
            set(self.game.rosters), {(self.target.owner, "sr", self.sr_uid)}
        )
        self.assertEqual(set(self.game.showcase_cooldowns), {("sr", self.sr_uid)})

    async def test_public_rosters_do_not_load_another_owners_private_record(self):
        self.save("sr", self.sr_uid, self.hysilens)
        with (
            patch.object(self.game.vault, "client") as client,
            patch.object(
                self.game.vault,
                "uids",
                side_effect=lambda owner, _game: (
                    [] if owner == self.target.owner else [self.sr_uid]
                ),
            ) as uids,
        ):
            view = await self.game.profile(self.target, "sr", "喵喵角色600000001")
        self.assertEqual(view.mode, "roster")
        self.assertNotIn("isSelfCookie", view.values)
        self.assertNotIn("index", view.values)
        client.assert_not_called()
        self.assertTrue(uids.call_args_list)
        self.assertTrue(
            all(call.args == (self.target.owner, "sr") for call in uids.call_args_list)
        )

    async def test_rank_badges_are_scoped_to_the_enabled_group_and_warm_build(self):
        self.save("gs", self.gs_uid, self.keqing)
        rankings = self.game.community.rankings
        target = replace(self.target, group="100")
        cid = str(self.keqing["id"])
        with (
            patch.object(rankings, "observe") as observe,
            patch.object(rankings, "badges", new_callable=AsyncMock) as badges,
            patch.object(
                self.game, "refresh_showcase", new_callable=AsyncMock
            ) as refresh,
        ):
            badges.return_value = {"ranks": {cid: 1}, "groupRank": True}
            for who, enabled in ((self.target, True), (target, False)):
                view = await self.game.profile_list(who, "gs", self.gs_uid, enabled, 10)
                self.assertNotIn("ranks", view.values)
            ranked = await self.game.profile_list(target, "gs", self.gs_uid, True, 10)
        self.assertEqual(ranked.values["ranks"], {cid: 1})
        observe.assert_called_once()
        badges.assert_awaited_once_with(self.game, target, "gs", self.gs_uid, {cid}, 10)
        refresh.assert_not_awaited()


class RosterEntryTests(unittest.IsolatedAsyncioTestCase):
    async def test_theater_alias_keeps_its_switch_and_artifacts_route_to_sr(self):
        from test_core import EntryTests

        await EntryTests.asyncSetUp(self)

        async def send(command):
            result = await self.plugin.profile_command(text=command, **self.event)
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            return result[0]

        self.plugin.admin.overrides["profile_stat"] = False
        with patch.object(
            self.plugin.game, "profile", new_callable=AsyncMock
        ) as profile:
            profile.return_value = "合成回执"
            self.assertFalse(await send("#202611剧诗角色列表"))
            self.assertFalse(await send("#星铁202611剧诗练度统计"))
            self.assertFalse(await send("#原神202611剧诗练度统计"))
            profile.assert_not_awaited()
            self.assertTrue(await send("#202611剧诗练度统计"))
            self.assertEqual(profile.await_args.args[1:3], ("gs", "202611剧诗练度统计"))
            self.assertTrue(await send("#遗器列表"))
            self.assertEqual(profile.await_args.args[1:3], ("sr", "遗器列表"))
            self.plugin.admin.overrides["profile_stat"] = True
            self.assertTrue(await send("#202611剧诗角色列表"))
