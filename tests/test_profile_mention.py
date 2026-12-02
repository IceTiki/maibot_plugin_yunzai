"""Public role detail lookups through the SDK and the SnowLuma receive hook."""

from __future__ import annotations

import tempfile
import asyncio
import json
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths

from plugin import Target, create_plugin


def text(content: str) -> dict:
    return {"type": "text", "data": content}


def at(user: str) -> dict:
    return {
        "type": "at",
        "data": {"target_user_id": user, "target_user_cardname": "群名片"},
    }


class ProfileMentionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.plugin = create_plugin()
        self.plugin.set_plugin_config(
            {"plugin": {"enabled": True, "config_version": "0.1.0"}}
        )
        self.plugin._set_context(
            PluginContext("tiki.yunzai", paths=PluginPaths(root, root))
        )
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)
        self.sender = Target("qq", "90001", "90002", "80001", "group-stream", "")
        bindings = self.plugin.game.store
        bindings.bind(self.sender.owner, "gs", "100000001")
        bindings.bind(self.owner("90003"), "gs", "100000002")
        bindings.bind(self.owner("90003"), "gs", "100000003")
        bindings.bind(self.owner("90003"), "sr", "800000004")
        bindings.bind(self.owner("90004"), "gs", "100000004")
        self.deliver = AsyncMock()
        deliver_patch = patch.object(self.plugin, "deliver", self.deliver)
        deliver_patch.start()
        self.addCleanup(deliver_patch.stop)

    def owner(self, user: str) -> str:
        return replace(self.sender, data_user=user).owner

    def event(self, parts: list[dict], shown: str = "") -> dict:
        return {
            "platform": "qq",
            "stream_id": self.sender.stream,
            "text": shown,
            "message": {
                "platform": "qq",
                "account_id": self.sender.account,
                "message_info": {
                    "user_info": {"user_id": self.sender.user},
                    "group_info": {"group_id": self.sender.group},
                },
                "raw_message": parts,
                "processed_plain_text": shown,
            },
        }

    async def test_sdk_uses_last_non_bot_mention_and_keeps_requester_context(self):
        event = self.event(
            [text("#刻晴面板 "), at("90004"), at("90003"), at("90001")],
            "#刻晴面板 @群名片@群名片@群名片",
        )
        query = AsyncMock(return_value="面板")
        with patch.object(self.plugin.game, "profile", query):
            self.assertEqual(
                await self.plugin.profile_command(**event), (True, None, 2)
            )
            await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertEqual(
            query.await_args.args[:3], (self.sender, "gs", "刻晴面板 100000003")
        )
        self.assertEqual(self.deliver.await_args.args[0], self.sender)

    async def test_cross_game_alias_selects_mentioned_binding_only_once(self):
        store = self.plugin.game.store
        owner = "account:" + self.sender.account
        store.alias(owner, "sr", "海风铃", "海瑟音")
        store.alias(owner, "sr", "海瑟音", "卡芙卡")
        snapshot = json.loads(Path(__file__).with_name("fixtures").joinpath("hysilens.json").read_bytes())
        uid = "800000004"
        store.save_avatars("sr", uid, {str(snapshot["id"]): snapshot})
        event = self.event([at("90003"), text("#海风铃面板")], "@群名片#海风铃面板")
        self.assertEqual(await self.plugin.followup(**event), {"action": "abort"})
        self.deliver.assert_not_awaited()
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        view = self.deliver.await_args.args[1]
        self.assertEqual(view.mode, "profile")
        self.assertEqual((view.values["game"], view.values["uid"]), ("sr", uid))
        self.assertEqual(view.values["avatar"]["id"], snapshot["id"])

    async def test_hook_parses_snowluma_segments_before_sdk_regex(self):
        event = self.event(
            [at("90003"), text("*卡芙卡"), text("伤害")], "@群名片*卡芙卡伤害"
        )
        query = AsyncMock(return_value="伤害")
        with patch.object(self.plugin.game, "profile", query):
            self.assertEqual(await self.plugin.followup(**event), {"action": "abort"})
            await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertEqual(
            query.await_args.args[:3], (self.sender, "sr", "卡芙卡伤害 800000004")
        )

    async def test_explicit_uid_precedes_unbound_mention(self):
        event = self.event(
            [text("#刻晴详情 100000005 "), at("99999")], "#刻晴详情 100000005 @群名片"
        )
        query = AsyncMock(return_value="详情")
        with patch.object(self.plugin.game, "profile", query):
            await self.plugin.profile_command(**event)
            await asyncio.gather(*self.plugin.inbox_tasks.values())
        self.assertEqual(
            query.await_args.args[:3], (self.sender, "gs", "刻晴详情 100000005")
        )

    async def test_unbound_mention_never_falls_back_or_uses_the_vault(self):
        event = self.event([text("#刻晴面板 "), at("99999")], "#刻晴面板 @群名片")
        query = AsyncMock()
        with patch.object(self.plugin.game, "profile", query):
            await self.plugin.profile_command(**event)
            await asyncio.gather(*self.plugin.inbox_tasks.values())
        query.assert_not_awaited()
        self.assertEqual(
            self.deliver.await_args.args[:2], (self.sender, "对方尚未绑定该游戏的UID")
        )

    async def test_real_profile_dispatch_uses_the_public_uid_cache(self):
        event = self.event([text("#刻晴面板 "), at("90003")], "#刻晴面板 @群名片")
        game = self.plugin.game
        character = {"game": "gs", "id": "10000042", "name": "刻晴"}
        row = {"id": 10000042}
        with (
            patch.object(game, "calc", AsyncMock(return_value=character)),
            patch.object(game, "ready_profile", AsyncMock(return_value=row)) as cache,
            patch.object(game.vault, "client") as vault,
            patch.object(game.vault, "uids") as credentials,
        ):
            self.assertEqual(
                await self.plugin.profile_command(**event), (True, None, 2)
            )
            await asyncio.gather(*self.plugin.inbox_tasks.values())
        cache.assert_awaited_once_with("gs", "100000003", "10000042")
        vault.assert_not_called()
        credentials.assert_not_called()
        target, view, _ = self.deliver.await_args.args
        self.assertEqual(target, self.sender)
        self.assertEqual(view.values["uid"], "100000003")

    async def test_text_spoof_and_non_profile_input_do_not_use_the_mention(self):
        query = AsyncMock()
        with patch.object(self.plugin.game, "profile", query):
            for parts, shown in (
                ([text("#刻晴面板 @群名片")], "#刻晴面板 @群名片"),
                ([text("#删除面板 "), at("90003")], "#删除面板 @群名片"),
            ):
                self.assertEqual(
                    await self.plugin.followup(**self.event(parts, shown)),
                    {"action": "continue"},
                )
        query.assert_not_awaited()

    async def test_pilot_ignores_mention_even_if_the_text_matches(self):
        event = self.event([text("#刻晴面板"), at("90003")], "#刻晴面板")
        self.plugin.config.groups = [self.sender.group]
        with patch.dict(
            "os.environ",
            {
                "YUNZAI_HELP_PILOT_GROUP": self.sender.group,
                "YUNZAI_PANEL_PILOT_ACCOUNT": self.sender.account,
                "YUNZAI_PANEL_PILOT_COMMAND": "#刻晴面板",
            },
        ):
            self.assertEqual(
                await self.plugin.followup(**event), {"action": "continue"}
            )
            self.assertEqual(
                await self.plugin.profile_command(**event), (False, None, 0)
            )
        self.deliver.assert_not_awaited()
