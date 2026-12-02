from __future__ import annotations

import asyncio
import base64
import json
import re
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths
from PIL import Image

from plugin import COMMANDS, create_plugin
from yunzai.transport import Target


class PrefixlessProfileTests(unittest.IsolatedAsyncioTestCase):
    uid = "100000001"

    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name)
        self.plugin = create_plugin()
        self.plugin.set_plugin_config(
            {"plugin": {"enabled": True, "config_version": "0.1.0"}}
        )
        self.ctx = PluginContext("tiki.yunzai", paths=PluginPaths(path, path))
        self.ctx.api.call = AsyncMock(return_value={"retcode": 0})
        self.plugin._set_context(self.ctx)
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)
        target = Target.read(self.event(""))
        fixture = Path(__file__).with_name("fixtures") / "keqing.json"
        avatar = json.loads(fixture.read_bytes())
        self.plugin.game.store.bind(target.owner, "gs", self.uid)
        self.plugin.game.store.save_avatars("gs", self.uid, {str(avatar["id"]): avatar})
        sr_fixture = fixture.with_name("hysilens.json")
        sr_avatar = json.loads(sr_fixture.read_bytes())
        self.plugin.game.store.bind(target.owner, "sr", self.uid)
        self.plugin.game.store.save_avatars(
            "sr", self.uid, {str(sr_avatar["id"]): sr_avatar}
        )

    def event(self, text: str, *parts: dict, group: str = "") -> dict:
        return {
            "platform": "qq",
            "user_id": "12345",
            "group_id": group,
            "stream_id": "test",
            "message": {
                "account_id": "bot",
                "user_info": {"user_id": "12345"},
                "raw_message": {
                    "type": "seglist",
                    "data": [{"type": "text", "data": {"text": text}}, *parts],
                },
            },
        }

    async def test_panel_and_talent_use_receive_hook_without_sdk_overlap(self) -> None:
        with patch.object(self.plugin, "deliver", new=AsyncMock()) as deliver:
            for command, expected in (
                ("刻晴老婆 面版", "profile"),
                ("原神刻晴 详情 100000001", "profile"),
                ("星铁海瑟音面板", "profile"),
                ("今日五星天赋列表", "talentStats"),
                ("我的周一天赋技能列表 100000001", "talentStats"),
            ):
                with self.subTest(command=command):
                    deliver.reset_mock()
                    self.assertFalse(
                        any(re.fullmatch(rx, command) for rx in COMMANDS.values())
                    )
                    self.assertEqual(
                        await self.plugin.followup(**self.event(command)),
                        {"action": "abort"},
                    )
                    await asyncio.gather(*self.plugin.inbox_tasks.values())
                    deliver.assert_awaited_once()
                    self.assertEqual(deliver.await_args.args[1].mode, expected)
            deliver.reset_mock()
            event = self.event("#刻晴面板")
            self.assertEqual(await self.plugin.followup(**event), {"action": "continue"})
            result = await self.plugin.profile_command(text="#刻晴面板", **event)
            self.assertTrue(result[0])
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            deliver.assert_awaited_once()

    async def test_prefixless_wiki_claims_only_enabled_characters(self):
        p = self.plugin
        account = Target.read(self.event("")).account
        p.game.store.alias("account:" + account, "sr", "海风铃", "海瑟音")
        p.game.store.alias("account:" + account, "sr", "海瑟音", "卡芙卡")
        with (
            patch("maibot_yunzai_services.abyss_stats.wiki_stats", new=AsyncMock(return_value={})),
            patch.object(p, "deliver", new=AsyncMock()) as send,
        ):
            for text, game, mode in (
                ("心海图鉴", "gs", "wiki"),
                ("喵喵星铁卡芙卡行迹", "sr", "talent"),
                ("刻晴命之座", "gs", "cons"),
                ("海风铃行迹", "sr", "talent"),
            ):
                self.assertEqual(await p.followup(**self.event(text)), {"action": "abort"})
                send.assert_not_awaited()
                await asyncio.gather(*p.inbox_tasks.values())
                view = send.await_args.args[1]
                self.assertEqual((view.values["game"], view.mode), (game, mode))
                if text == "海风铃行迹":
                    self.assertEqual(str(view.values["id"]), "1410")
                send.reset_mock()
            p.admin.overrides.update(char_talent=False, char_wiki=False)
            for text in ("心海图鉴", "刻晴技能", "我的工作资料"):
                self.assertEqual(await p.followup(**self.event(text)), {"action": "continue"})
            send.assert_not_awaited()

    async def test_unknown_chat_does_not_consume_group_cooldown(self) -> None:
        options = {"botAlias": ["麦麦"], "onlyReplyAt": 1, "groupCD": 250}
        with (
            patch.object(self.plugin, "group_options", return_value=options),
            patch.object(self.plugin, "deliver", new=AsyncMock()) as deliver,
        ):
            for command in ("麦麦 随便的角色详情", "刻晴面板", "麦麦 未知面板图列表"):
                self.assertEqual(
                    await self.plugin.followup(**self.event(command, group="101")),
                    {"action": "continue"},
                )
            deliver.assert_not_awaited()
            self.assertFalse(self.plugin.command_cooldowns)
            self.assertEqual(
                await self.plugin.followup(**self.event("麦麦 刻晴面板", group="101")),
                {"action": "abort"},
            )
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            deliver.assert_awaited_once()

    async def test_bare_panel_respects_the_existing_setting(self) -> None:
        original_option = self.plugin.option
        with (
            patch.object(
                self.plugin,
                "option",
                side_effect=lambda key: False if key == "avatar_profile" else original_option(key),
            ),
            patch.object(self.plugin, "deliver", new=AsyncMock()) as deliver,
        ):
            self.assertEqual(
                await self.plugin.followup(**self.event("刻晴面板")),
                {"action": "continue"},
            )
            deliver.assert_not_awaited()

    async def test_gallery_upload_list_and_delete_without_prefix(self) -> None:
        self.plugin.config.owners = ["12345"]
        img = BytesIO()
        Image.new("RGB", (16, 16), "purple").save(img, format="PNG")
        image = {
            "type": "image",
            "data": "base64://" + base64.b64encode(img.getvalue()).decode(),
        }
        with patch.object(self.plugin, "deliver", new=AsyncMock()) as deliver:
            self.assertEqual(
                await self.plugin.followup(**self.event("添加刻晴面板图", image)),
                {"action": "abort"},
            )
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            deliver.assert_awaited_once()
            self.assertIn("成功添加1张", deliver.await_args.args[1])
            self.assertEqual(
                await self.plugin.followup(**self.event("刻晴面板图列表")),
                {"action": "abort"},
            )
            self.assertEqual(
                await self.plugin.followup(**self.event("移除刻晴面板图1")),
                {"action": "abort"},
            )
            await asyncio.gather(*self.plugin.inbox_tasks.values())
            self.assertEqual(deliver.await_args.args[1], "删除成功")
