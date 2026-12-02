from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import test_core
from yunzai.talent_refresh import refresh_talents
from yunzai.transport import Target


class TalentRefreshTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_core.EntryTests.asyncSetUp

    async def test_full_showcase_write_before_talent_commit(self):
        store = self.plugin.game.store
        other = type(store)(store.path)
        role = "1107"
        roster = {role: {"id": 1107, "weapon": {"id": 1}, "trees": {"1": 1}}}
        showcase = {
            role: {
                "id": 1107,
                "weapon": {"id": 2},
                "trees": {"2": 1},
                "talent": {"a": 2, "e": 8},
            }
        }
        client = SimpleNamespace(
            region=SimpleNamespace(value="cn"),
            request=AsyncMock(
                return_value={
                    "skills": [{"point_id": "a1", "anchor": "Point01", "cur_level": 5}]
                }
            ),
        )
        original_save = store.save_avatars

        for uid, already_saved in (("100000001", False), ("100000002", True)):
            with self.subTest(already_saved=already_saved):
                if already_saved:
                    store.save_avatars(
                        "sr", uid, {role: {**roster[role], "talent": {"e": 3}}}
                    )

                def save_after_showcase(game, uid, avatars, **kwargs):
                    other.save_avatars(game, uid, showcase)
                    self.assertEqual(avatars[role]["talent"], {"a": 5})
                    return original_save(game, uid, avatars, **kwargs)

                with patch.object(
                    store, "save_avatars", side_effect=save_after_showcase
                ):
                    self.assertEqual(
                        await refresh_talents(store, client, "sr", uid, roster), 1
                    )
                saved = store.avatars("sr", uid)[role]
                self.assertEqual(saved["talent"], {"a": 5, "e": 8})
                self.assertEqual(saved["weapon"], showcase[role]["weapon"])
                self.assertEqual(saved["trees"], showcase[role]["trees"])

    async def _run_command(self, game, uid, command, client, roster):
        plugin = self.plugin
        owner = Target.read(self.event).owner
        with (
            patch.object(plugin.game.vault, "client", return_value=client) as auth,
            patch.object(
                plugin.game, "mys_avatars", new=AsyncMock(return_value=roster)
            ),
        ):
            accepted = await plugin.profile_command(**self.event, text=command)
            self.assertTrue(accepted[0])
            await asyncio.gather(*plugin.inbox_tasks.values())
            auth.assert_called_once_with(owner, game, uid)
        return self.ctx.send.text.await_args.args[0]

    async def test_genshin_counts_only_success_and_keeps_existing_equipment(self):
        uid, good, empty, failed = "100000001", "10000042", "10000016", "10000002"
        old = {
            role: {
                "id": int(role),
                "weapon": {"id": 11509},
                "talent": {"a": 2},
                "_talent": 10,
            }
            for role in (good, empty, failed)
        }
        self.plugin.game.store.save_avatars("gs", uid, old)

        async def detail(path, *, method, params):
            self.assertEqual((path, method), ("sync/avatar/detail", "GET"))
            self.assertEqual(params["uid"], uid)
            role = str(params["avatar_id"])
            if role == failed:
                raise TimeoutError
            if role == empty:
                return {"skill_list": [{"id": 1, "max_level": 10, "level_current": 7}]}
            return {
                "skill_list": [
                    {"id": index, "max_level": cap, "level_current": level}
                    for index, cap, level in (
                        (30, 10, 9),
                        (5, 1, 1),
                        (10, 10, 7),
                        (20, 10, 8),
                    )
                ]
            }

        roster = {role: {"id": int(role), "weapon": {"id": 0}} for role in old}
        client = SimpleNamespace(request_calculator=AsyncMock(side_effect=detail))
        reply = await self._run_command(
            "gs", uid, f"#更新角色天赋{uid}", client, roster
        )
        self.assertEqual(
            reply,
            "角色天赋更新成功，共1个角色\n你现在可以通过【#练度统计】【#天赋统计】来查看角色信息了...",
        )
        client.request_calculator.assert_awaited()
        saved = self.plugin.game.store.avatars("gs", uid)
        self.assertEqual(saved[good]["talent"], {"a": 7, "e": 8, "q": 9})
        self.assertEqual(saved[good]["weapon"], old[good]["weapon"])
        self.assertEqual(saved[empty], old[empty])
        self.assertEqual(saved[failed], old[failed])
        self.assertGreater(saved[good]["_talent"], 10)

    async def test_starrail_owned_skills_preserve_trees_and_report_empty(self):
        uid, role = "100000001", "1107"
        old = {
            "id": int(role),
            "talent": {"a": 3, "t": 4},
            "trees": {"1": 1},
            "_talent": 10,
        }
        self.plugin.game.store.save_avatars("sr", uid, {role: old})
        request = AsyncMock(
            return_value={
                "skills": [
                    {"point_id": "a1", "anchor": "Point01", "cur_level": 5},
                    {"point_id": "b1", "anchor": "Point04", "cur_level": 0},
                    {"point_id": "c1", "anchor": "Point05", "cur_level": 1},
                ]
            }
        )
        client = SimpleNamespace(region=SimpleNamespace(value="cn"), request=request)
        roster = {role: {"id": int(role), "trees": {}}}
        reply = await self._run_command(
            "sr", uid, f"*更新角色行迹{uid}", client, roster
        )
        self.assertEqual(
            reply,
            "角色行迹更新成功，共1个角色\n你现在可以通过【*练度统计】来查看角色信息了...",
        )
        self.assertEqual(request.await_args.kwargs["params"]["tab_from"], "TabOwned")
        saved = self.plugin.game.store.avatars("sr", uid)
        self.assertEqual(saved[role]["talent"], {"a": 5, "t": 4})
        self.assertEqual(saved[role]["trees"], old["trees"])
        request.return_value = {"skills": []}
        reply = await self._run_command(
            "sr", uid, f"*刷新角色行迹{uid}", client, roster
        )
        self.assertEqual(reply, "角色行迹未能更新...")
        self.assertEqual(self.plugin.game.store.avatars("sr", uid), saved)
