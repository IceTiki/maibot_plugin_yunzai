from __future__ import annotations

import asyncio
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths

from plugin import COMMUNITY_PATTERN, create_plugin
from maibot_yunzai_services.media import MiaoView
from yunzai.media import calculate


class ProfileGrowthTests(unittest.TestCase):
    uid = "100000001"
    avatar = {
        "10000042": {
            "id": "10000042",
            "level": 60,
            "promote": 3,
            "cons": 6,
            "talent": {"a": 3, "e": 4, "q": 5},
        }
    }

    def grow(self, arguments: str, **kwargs: Any) -> dict | str:
        return calculate("grow", text=f"#养成计算 {arguments}", **kwargs)

    def test_positional_talents_follow_original_default_values(self) -> None:
        for text, expected in [
            ("刻晴 90 5", (5, 5, 5)),
            ("刻晴 90 5 6", (5, 6, 6)),
            ("刻晴：等级90、天赋10/10/10", (10, 10, 10)),
        ]:
            with self.subTest(text=text):
                result = self.grow(text)
                self.assertEqual(tuple(result["to"][key] for key in "aeq"), expected)
        self.assertIn("天赋最高10", self.grow("刻晴 90 5 6 7 8"))

    def test_local_talents_exclude_constellations_and_excess_uses_fresh_character(
        self,
    ) -> None:
        local = self.grow("刻晴 等级70", uid=self.uid, avatars=self.avatar)
        self.assertEqual(
            local["curr"], {"level": 60, "promote": 3, "a": 3, "e": 4, "q": 5}
        )
        self.assertEqual(local["uid"], self.uid)
        for text in ("刻晴 等级50", "刻晴 天赋 2"):
            with self.subTest(text=text):
                fresh = self.grow(text, uid=self.uid, avatars=self.avatar)
                self.assertEqual(
                    fresh["curr"], {"level": 1, "promote": 0, "a": 1, "e": 1, "q": 1}
                )
                self.assertEqual(fresh["uid"], "")
                self.assertIn("练度已超过目标", fresh["notice"][0])

    def test_explicit_start_uses_its_ascension_and_fresh_talents(self) -> None:
        result = self.grow(
            "刻晴 等级40+到80+ 天赋 6", uid=self.uid, avatars=self.avatar
        )
        self.assertEqual(
            result["curr"], {"level": 40, "promote": 2, "a": 1, "e": 1, "q": 1}
        )
        self.assertEqual(
            result["to"], {"level": 80, "promote": 6, "a": 6, "e": 6, "q": 6}
        )
        self.assertEqual(result["uid"], "")

    def test_weapon_range_maximum_and_extra_targets(self) -> None:
        result = self.grow("雾切 50-80+")
        self.assertEqual(result["curr"], {"level": 50, "promote": 2})
        self.assertEqual(result["to"], {"level": 80, "promote": 6})
        self.assertEqual(result["moraTotal"], "592,718")
        self.assertEqual(self.grow("无锋剑")["to"], {"level": 70, "promote": 4})
        self.assertIn("无锋剑最高70级", self.grow("无锋剑 70+"))
        self.assertIn("雾切之回光最高90级", self.grow("雾切 50 80"))


class ProfileGrowthCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_registered_command_queues_growth_and_preserves_whitespace(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        plugin = create_plugin()
        plugin.set_plugin_config(
            {"plugin": {"enabled": True, "config_version": "0.1.0"}}
        )
        plugin._set_context(PluginContext("tiki.yunzai", paths=PluginPaths(root, root)))
        await plugin.on_load()
        self.addAsyncCleanup(plugin.on_unload)
        group_options = {"disable": ["群排行"]}
        plugin.legacy_groups["12345"] = {"99999": group_options}

        def event(text: str) -> dict:
            return {
                "text": text,
                "platform": "qq",
                "group_id": "99999",
                "user_id": "54321",
                "stream_id": "test",
                "message": {
                    "account_id": "12345",
                    "raw_message": [{"type": "text", "data": text}],
                },
            }

        commands = [
            "#养成计算 雾切 80",
            "#养成计算" + " " * 70 + "雾切 80",
            "#养成计算" + " " * 71 + "雾切 80",
            "#原神培养计算 雾切 80",
        ]
        unrelated = "晚上聊聊怎么养成角色"
        with (
            patch.object(plugin.game, "calc", wraps=plugin.game.calc) as calculate_async,
            patch.object(plugin, "deliver", new_callable=AsyncMock) as deliver,
        ):
            self.assertIsNone(re.fullmatch(COMMUNITY_PATTERN, unrelated))
            self.assertEqual(
                await plugin.followup(**event(unrelated)), {"action": "continue"}
            )
            group_options["disable"] = ["喵喵:角色面板"]
            self.assertEqual(
                await plugin.community_command(**event(commands[0])), (False, None, 0)
            )
            group_options["disable"] = ["群排行"]
            for command in commands:
                self.assertIsNotNone(re.fullmatch(COMMUNITY_PATTERN, command))
                self.assertEqual(
                    await plugin.community_command(**event(command)), (True, None, 2)
                )
            calculate_async.assert_not_awaited()
            deliver.assert_not_awaited()
            await asyncio.gather(*plugin.inbox_tasks.values())

        self.assertEqual(calculate_async.await_count, len(commands))
        replies = [call.args[1] for call in deliver.await_args_list]
        self.assertEqual(len(replies), 2 * len(commands))
        self.assertEqual(
            replies[::2], ["正在计算雾切之回光的养成材料，请稍候..."] * len(commands)
        )
        views = replies[1::2]
        for view in views:
            self.assertIsInstance(view, MiaoView)
            self.assertEqual(view.mode, "grow")
        data = [view.values["data"] for view in views]
        self.assertEqual(data, [data[0]] * len(commands))
        self.assertEqual(data[0]["curr"], {"level": 1, "promote": 0})
        self.assertEqual(data[0]["to"], {"level": 80, "promote": 5})
        self.assertEqual(data[0]["moraTotal"], "694,968")
