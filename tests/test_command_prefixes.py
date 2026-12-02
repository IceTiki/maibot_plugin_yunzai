"""Replay original TRSS command prefixes through both MaiBot entry paths."""

import asyncio
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths
from plugin import COMMANDS, MiaoView, create_plugin
from maibot_yunzai_services.chat_tools import Draft
from yunzai.prefixes import normalize_prefix
from yunzai.transport import Target


class PrefixNormalizationTests(unittest.TestCase):
    def test_marker_order_and_compound_game_prefixes(self):
        for text, expected in (
            (" ＃  崩铁卡芙卡图鉴", "#星铁卡芙卡图鉴"),
            ("井星穹铁道卡芙卡图鉴", "#星铁卡芙卡图鉴"),
            ("※崩坏星穹铁道穹轨卡芙卡图鉴", "#星铁卡芙卡图鉴"),
            ("#绝区邦布", "#绝区零邦布"),
            ("％绝区零邦布", "#绝区零邦布"),
            (" / 绝区邦布", "#绝区零邦布"),
            ("星铁%邦布", "#星铁%邦布"),
            ("你好，崩铁和绝区", "你好，崩铁和绝区"),
        ):
            with self.subTest(text=text):
                self.assertEqual(normalize_prefix(text), expected)
        self.assertEqual(normalize_prefix("/邦布", slash_to_hash=False), "/邦布")


class PrefixDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.plugin = create_plugin()
        self.plugin.set_plugin_config(
            {"plugin": {"enabled": True, "config_version": "0.1.0"}, "owners": ["9"]}
        )
        self.plugin._set_context(PluginContext("tiki.yunzai", paths=PluginPaths(root, root)))
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)

    def event(self, text, *extra, group="", user="9"):
        return {
            "text": text,
            "platform": "qq",
            "user_id": user,
            "group_id": group,
            "stream_id": "test",
            "message": {
                "account_id": "8",
                "user_info": {"user_id": user},
                "raw_message": [{"type": "text", "data": text}, *extra],
            },
        }

    async def drain(self):
        await asyncio.gather(*self.plugin.inbox_tasks.values())

    async def test_calendar_aliases_queue_the_right_game_and_mode(self):
        p = self.plugin
        with (
            patch("maibot_yunzai_services.community.calendar", new_callable=AsyncMock) as fetch,
            patch.object(p, "deliver", new_callable=AsyncMock) as deliver,
        ):
            for command, game, listed in (
                ("喵喵日历", "gs", False), ("#喵喵#日历列表", "gs", True),
                ("##日历", "gs", False), ("#星铁星铁日历列表", "sr", True),
                ("#绝区零绝区零日历", "zzz", False),
            ):
                with self.subTest(command=command):
                    self.assertIsNotNone(re.fullmatch(COMMANDS["community"], command))
                    self.assertEqual(await p.followup(**self.event(command)), {"action": "abort"})
                    fetch.assert_not_awaited()
                    await self.drain()
                    fetch.assert_awaited_once_with(p.game, game, listed)
                    deliver.assert_awaited_once()
                    fetch.reset_mock()
                    deliver.reset_mock()
            for command, game in (("*日历", "sr"), ("%日历列表", "zzz")):
                self.assertEqual(await p.community_command(**self.event(command)), (True, None, 2))
                fetch.assert_not_awaited()
                await self.drain()
                fetch.assert_awaited_once_with(p.game, game, command.endswith("列表"))
                fetch.reset_mock()
            p.legacy_groups["8"] = {"77": {"disable": ["喵喵:角色资料"]}}
            for command in ("喵喵日历", "喵喵日历好看吗", "日历", "日历列表"):
                self.assertEqual(await p.followup(**self.event(command, group="77")), {"action": "continue"})
            fetch.assert_not_awaited()

    async def test_simulation_queues_weapon_path_and_mentions_the_sender(self):
        p = self.plugin
        user, group = "12345", "77"
        event = self.event("定轨", group=group, user=user)
        event["message"]["user_info"]["user_cardname"] = "群名片"
        with (
            patch("plugin.simulate", return_value="定轨成功") as run,
            patch.object(p.chat_tools, "send_parts", new_callable=AsyncMock) as send,
        ):
            self.assertEqual(await p.simulation_command(**event), (True, None, 2))
            run.assert_not_called()
            await self.drain()
            self.assertEqual(run.call_args.kwargs["quota_name"], "群名片")
            parts, delay = send.await_args.args[-2:]
            self.assertEqual(parts[0], {"type": "at", "data": {"qq": user}})
            self.assertEqual(parts[1]["data"]["text"], "定轨成功")
            self.assertEqual(delay, 0)

    async def test_native_role_card_aliases_accept_repeated_hashes(self):
        with (
            patch("plugin.chronicle", new=AsyncMock(return_value="角色卡片")) as fetch,
            patch.object(self.plugin, "deliver", new_callable=AsyncMock),
        ):
            for text in ("角色", "角色卡片", "##角色卡片", "###角色3"):
                with self.subTest(text=text):
                    self.assertIsNotNone(re.fullmatch(COMMANDS["chronicle"], text))
                    self.assertEqual(await self.plugin.chronicle_command(**self.event(text)), (True, None, 2))
                    fetch.assert_not_awaited()
                    await self.drain()
                    self.assertEqual(fetch.await_args.args[3], text.lstrip("#"))
                    fetch.reset_mock()

    async def test_native_abyss_floor_accepts_omitted_hash_or_uid(self):
        with (
            patch("plugin.chronicle", new=AsyncMock(return_value="楼层")) as fetch,
            patch.object(self.plugin, "deliver", new_callable=AsyncMock),
        ):
            for text in ("深渊十二层", "##深境螺旋第九层", "上期深渊十层123456789"):
                with self.subTest(text=text):
                    self.assertIsNotNone(re.fullmatch(COMMANDS["chronicle"], text))
                    self.assertEqual(await self.plugin.chronicle_command(**self.event(text)), (True, None, 2))
                    fetch.assert_not_awaited()
                    await self.drain()
                    self.assertEqual(fetch.await_args.args[3], text.lstrip("#"))
                    fetch.reset_mock()

    async def test_guides_claim_real_roles_before_fetching(self):
        p = self.plugin
        p.game.store.alias("account:8", "gs", "我的雷猫", "刻晴")
        with (
            patch("maibot_yunzai_services.community.strategy.command", new=AsyncMock(return_value=b"guide")) as guide,
            patch.object(p.game, "profile", new=AsyncMock(return_value=b"sheet")) as material,
            patch.object(p, "deliver", new_callable=AsyncMock) as deliver,
        ):
            for text, worker in (
                ("我的雷猫攻略4", guide), ("#更新刻晴攻略1", guide),
                ("刻晴突破", material), ("星铁符玄素材", material),
                ("#更新刻晴材料", material),
            ):
                with self.subTest(text=text):
                    self.assertEqual(await p.followup(**self.event(text, group="77")), {"action": "abort"})
                    worker.assert_not_awaited()
                    await self.drain()
                    worker.assert_awaited_once()
                    deliver.assert_awaited_once()
                    worker.reset_mock()
                    deliver.reset_mock()
            self.assertEqual(await p.community_command(**self.event("#攻略说明")), (True, None, 2))
            guide.assert_not_awaited()
            await self.drain()
            guide.assert_awaited_once()
            guide.reset_mock()
            for text in ("旅游攻略", "开会材料", "符玄攻略3", "星铁刻晴攻略"):
                with self.subTest(text=text):
                    self.assertEqual(await p.followup(**self.event(text)), {"action": "continue"})
            p.legacy_groups["8"] = {"77": {"disable": ["米游社攻略", "角色素材"]}}
            for text in ("#攻略说明", "我的雷猫攻略4", "刻晴突破"):
                self.assertEqual(await p.followup(**self.event(text, group="77")), {"action": "continue"})
            guide.assert_not_awaited()
            material.assert_not_awaited()

    async def test_draw_image_uses_group_recall_except_on_rare_results(self):
        p = self.plugin
        command = "#十连"
        event = self.event(command, group="77", user="12345")
        options = {"delMsg": 42}
        p.legacy_groups["8"] = {"77": options}
        with (
            patch("plugin.simulate") as draw,
            patch("plugin.render_miao", return_value=b"fixture"),
            patch.object(p.chat_tools, "send_parts", new_callable=AsyncMock) as recalling,
            patch.object(p.ctx.send, "image", new_callable=AsyncMock) as direct,
        ):
            for five, four, delay in ((0, 3, 42), (0, 4, 42), (1, 1, 42), (0, 1, 0)):
                with self.subTest(five=five, four=four, delay=delay):
                    options["delMsg"] = delay
                    draw.return_value = MiaoView("simulation", {"data": {"nowFive": five, "nowFour": four}})
                    self.assertEqual(await p.simulation_command(**event), (True, None, 2))
                    draw.assert_not_called()
                    await self.drain()
                    if five == 0 and four < 4 and delay:
                        self.assertEqual(recalling.await_args.args[-1], delay)
                        direct.assert_not_awaited()
                    else:
                        direct.assert_awaited_once()
                        recalling.assert_not_awaited()
                    draw.reset_mock()
                    direct.reset_mock()
                    recalling.reset_mock()

    async def test_slash_switch_preserves_existing_sdk_commands(self):
        p = self.plugin
        new = self.event("/绝区邦布")
        native = self.event("/绝区零邦布")
        self.assertIsNone(re.fullmatch(COMMANDS["chronicle"], new["text"]))
        self.assertIsNotNone(re.fullmatch(COMMANDS["chronicle"], native["text"]))
        self.assertTrue(p.config.slash_to_hash)
        with (
            patch("plugin.chronicle", new=AsyncMock(return_value="邦布")) as fetch,
            patch.object(p, "deliver", new=AsyncMock()),
        ):
            self.assertEqual(await p.followup(**new), {"action": "abort"})
            await self.drain()
            self.assertEqual(fetch.await_count, 1)
            p.config.slash_to_hash = False
            self.assertEqual(await p.followup(**new), {"action": "continue"})
            self.assertEqual(await p.followup(**native), {"action": "continue"})
            self.assertTrue((await p.chronicle_command(**native))[0])
            await self.drain()
            self.assertEqual(fetch.await_count, 2)
            self.assertEqual(fetch.await_args.args[2:4], ("zzz", "邦布"))

    async def test_existing_sdk_route_uses_normalized_game_and_wiki(self):
        event = self.event("#崩铁卡芙卡图鉴")
        self.assertIsNotNone(re.fullmatch(COMMANDS["profile"], event["text"]))
        with (
            patch.object(self.plugin.game, "profile", new=AsyncMock(return_value="资料")) as profile,
            patch.object(self.plugin, "deliver", new=AsyncMock()) as deliver,
        ):
            self.assertEqual(await self.plugin.followup(**event), {"action": "continue"})
            self.assertTrue((await self.plugin.profile_command(**event))[0])
            await self.drain()
        self.assertEqual(profile.await_args.args[1:3], ("sr", "卡芙卡图鉴"))
        deliver.assert_awaited_once()

    async def test_hook_recognizes_fullwidth_wiki_and_zenless_and_queues(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def chronicle(*args, **kwargs):
            started.set()
            await release.wait()
            return "邦布"

        with (
            patch("plugin.chronicle", side_effect=chronicle) as fetch,
            patch.object(self.plugin.game, "profile", new=AsyncMock(return_value="资料")) as profile,
            patch.object(self.plugin, "deliver", new=AsyncMock()),
        ):
            self.assertEqual(
                await self.plugin.followup(**self.event("※ 崩坏星穹铁道卡芙卡图鉴")),
                {"action": "abort"},
            )
            try:
                self.assertEqual(
                    await asyncio.wait_for(self.plugin.followup(**self.event("#绝区邦布")), 1),
                    {"action": "abort"},
                )
                await asyncio.wait_for(started.wait(), 1)
                self.assertEqual(fetch.await_args.args[2:4], ("zzz", "邦布"))
                self.assertEqual(profile.await_args.args[1:3], ("sr", "卡芙卡图鉴"))
            finally:
                release.set()
            await self.drain()

    async def test_hook_preserves_raw_keyword_and_quoted_gallery_inputs(self):
        reply = {"type": "reply", "data": {"target_message_id": "quoted"}}
        with (
            patch.object(self.plugin.cards.gallery, "inputs", new=AsyncMock(return_value=[])) as images,
            patch.object(self.plugin, "deliver", new=AsyncMock()),
            patch.object(self.plugin.chat_tools, "handle", new=AsyncMock(return_value=False)) as keyword,
        ):
            self.assertEqual(
                await self.plugin.followup(**self.event("＃上传刻晴面板图", reply)),
                {"action": "abort"},
            )
            await self.drain()
            self.assertEqual(images.await_args.args[2][-1], reply)
            normal = "崩铁今天有点忙"
            self.assertEqual(await self.plugin.followup(**self.event(normal)), {"action": "continue"})
            self.assertEqual(keyword.await_args.args[2], normal)
            self.assertEqual(
                await self.plugin.followup(**self.event("※不存在的测试角色图鉴")),
                {"action": "continue"},
            )

    async def test_scope_draft_and_pilot_are_applied_before_prefix_claim(self):
        event = self.event("＃崩铁卡芙卡图鉴", group="100")
        with patch.object(self.plugin.game, "profile", new=AsyncMock(return_value="资料")) as profile:
            self.plugin.config.groups = ["101"]
            self.assertEqual(await self.plugin.followup(**event), {"action": "continue"})
            self.plugin.config.groups = ["100"]
            with patch.dict(
                "os.environ",
                {
                    "YUNZAI_HELP_PILOT_GROUP": "100",
                    "YUNZAI_PANEL_PILOT_ACCOUNT": "8",
                    "YUNZAI_PANEL_PILOT_COMMAND": "#刻晴面板",
                },
            ):
                self.assertEqual(await self.plugin.followup(**event), {"action": "continue"})
                self.assertFalse((await self.plugin.profile_command(**event))[0])
            self.plugin.game.expect(Target.read(event), "file", "gs")
            self.assertEqual(await self.plugin.followup(**event), {"action": "continue"})
            same_session = self.event("#崩铁卡芙卡图鉴", group="100")
            self.assertFalse((await self.plugin.profile_command(**same_session))[0])
            profile.assert_not_awaited()

    async def test_group_permissions_and_keyword_draft_remain_in_force(self):
        p = self.plugin
        event = self.event("＃崩铁卡芙卡图鉴", group="100", user="10")
        with (
            patch.object(p.game, "profile", new=AsyncMock(return_value="资料")) as profile,
            patch.object(p, "deliver", new=AsyncMock()),
            patch.object(p, "group_options", return_value={"disable": ["喵喵:角色资料"]}),
        ):
            self.assertEqual(await p.followup(**event), {"action": "continue"})
            profile.assert_not_awaited()

        target = Target.read(event)
        p.chat_tools.drafts[target.conversation] = Draft("100", "test", time.monotonic() + 60)
        with patch.object(p.game, "profile", new=AsyncMock()) as profile:
            self.assertEqual(await p.followup(**event), {"action": "abort"})
            draft = p.chat_tools.drafts[target.conversation]
            self.assertEqual(draft.parts[0]["data"]["text"], event["text"])
            profile.assert_not_awaited()
