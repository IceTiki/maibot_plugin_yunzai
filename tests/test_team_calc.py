from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths

from plugin import create_plugin
from maibot_yunzai_services.admin import Admin
from maibot_yunzai_services.media import MiaoView
from maibot_yunzai_services.transport import Target


class TeamCalcTests(unittest.IsolatedAsyncioTestCase):
    uid = "100000101"
    solo_title = "Q总伤害·超激化"
    team_title = "刻九万妲Q激化总伤"

    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = Path(tmp.name)
        self.plugin = create_plugin()
        self.plugin.set_plugin_config(
            {
                "plugin": {"enabled": True, "config_version": "0.1.0"},
                "owners": ["12345"],
            }
        )
        self.ctx = PluginContext("tiki.yunzai", paths=PluginPaths(data, data))
        self.ctx.send.image = AsyncMock(return_value=True)
        self.plugin._set_context(self.ctx)
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)

        self.target = Target("qq", "bot", "12345", "100", "", "")
        self.game = self.plugin.game
        fixture = Path(__file__).parent / "fixtures" / "keqing.json"
        self.avatar = json.loads(fixture.read_bytes())
        self.char_id = str(self.avatar["id"])
        self.game.store.bind(self.target.owner, "gs", self.uid)
        self.game.store.save_avatars("gs", self.uid, {self.char_id: self.avatar})

    async def panel(self, **kwargs) -> dict:
        return await self.game.calc("panel", game="gs", avatar=self.avatar, **kwargs)

    def setting(self, suffix: str, *, owner: bool = True):
        return self.plugin.admin.command(
            self.plugin.config, "喵喵设置组队" + suffix, owner
        )

    async def test_setting_controls_the_fixed_original_panel_rules(self) -> None:
        self.assertFalse(self.game.team_calc())
        solo = await self.panel()
        self.assertEqual(solo["damage"][-1]["title"], self.solo_title)
        self.assertAlmostEqual(solo["rank_damage"], 94371.0467985794)
        self.assertEqual(self.setting("开启", owner=False), "只有主人可以使用此命令")
        self.assertFalse(self.game.team_calc())

        settings = self.setting("开启")
        self.assertTrue(settings.values["cfg"]["team_calc"])
        self.assertTrue(Admin(self.game.store).value(self.plugin.config, "team_calc"))
        team = await self.panel()
        self.assertEqual(team["damage"][-1]["title"], self.team_title)
        self.assertAlmostEqual(team["rank_damage"], 345725.97472348553)
        fifth = await self.game.profile(self.target, "gs", "刻晴伤害5", group_rank=False)
        self.assertEqual(fifth.values["index"], 5)
        self.assertEqual(await self.panel(teamCalc=False), solo)
        self.setting("关闭")
        self.assertEqual(await self.panel(), solo)
        with self.assertRaisesRegex(ValueError, "刻晴最多只支持4种伤害计算"):
            await self.game.profile(self.target, "gs", "刻晴伤害5", group_rank=False)

    async def test_rank_cache_holds_both_modes_and_uses_the_same_damage_values(self) -> None:
        ranks = self.game.community.rankings
        ranks.observe(self.target, "gs", self.uid, [self.char_id])
        group = (self.target.account, self.target.group)

        async def metrics():
            return await ranks.metrics(self.game, "gs", ranks.members(group, "gs"))

        solo = (await metrics())[0]
        self.assertEqual(solo["dmgTitle"], self.solo_title)
        self.assertAlmostEqual(solo["avg"], 94371.0467985794)
        self.setting("开启")
        team = (await metrics())[0]
        self.assertEqual(team["dmgTitle"], self.team_title)
        self.assertAlmostEqual(team["avg"], 345725.97472348553)
        with patch.object(self.game, "calc", new=AsyncMock()) as calc:
            self.setting("关闭")
            self.assertEqual(await metrics(), [solo])
            self.setting("开启")
            self.assertEqual(await metrics(), [team])
            calc.assert_not_awaited()

    async def test_panel_and_changed_damage_views_receive_the_active_setting(self) -> None:
        with patch.object(
            Target, "session", new=AsyncMock(return_value="local")
        ), patch("plugin.render_miao", return_value=b"mock local renderer") as render:
            for suffix, cmd, enabled in [
                ("关闭", "刻晴面板", False),
                ("开启", "刻晴伤害换零命换精5雾切", True),
            ]:
                self.setting(suffix)
                view = await self.game.profile(self.target, "gs", cmd, group_rank=False)
                self.assertIsInstance(view, MiaoView)
                self.assertIs(view.values["teamCalc"], enabled)
                self.setting("关闭" if enabled else "开启")
                await self.plugin.deliver(self.target, view)
                self.assertIs(render.call_args.args[0].values["teamCalc"], enabled)
                if enabled:
                    self.assertEqual(view.values["avatar"]["cons"], 0)
                    self.assertEqual(view.values["avatar"]["weapon"]["affix"], 5)
