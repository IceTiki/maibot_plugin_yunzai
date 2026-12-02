"""Replay grouped role lookups through declarations registered with the MaiBot SDK."""

import asyncio
import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths

from plugin import Target, create_plugin


class GroupQueryTests(unittest.IsolatedAsyncioTestCase):
    bot = "90001"
    sender = "90002"
    peer = "90003"
    quoted_author = "90004"
    unbound = "90005"
    group = "80001"
    own_uid = "100000001"
    first_peer_uid = "100000002"
    peer_uid = "100000003"
    quoted_uid = "100000004"
    explicit_uid = "100000005"

    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name)
        self.plugin = create_plugin()
        self.plugin.set_plugin_config(
            {"plugin": {"enabled": True, "config_version": "0.1.0"}}
        )
        self.plugin._set_context(
            PluginContext("tiki.yunzai", paths=PluginPaths(path, path))
        )
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)
        self.context = Target.read(self.event(""))
        self.game = self.plugin.game
        for user, uid in (
            (self.sender, self.own_uid),
            (self.peer, self.first_peer_uid),
            (self.peer, self.peer_uid),
            (self.quoted_author, self.quoted_uid),
        ):
            self.game.store.bind(replace(self.context, data_user=user).owner, "gs", uid)
        self.components = {
            entry["metadata"]["handler_name"]: entry
            for entry in self.plugin.get_components()
            if "handler_name" in entry["metadata"]
        }
        self.deliver = AsyncMock()
        override = patch.object(self.plugin, "deliver", self.deliver)
        override.start()
        self.addCleanup(override.stop)

    @staticmethod
    def at(user: str) -> dict:
        return {
            "type": "at",
            "data": {"target_user_id": user, "target_user_cardname": "群名片"},
        }

    def quote(self, *, host: bool) -> dict:
        metadata = {
            "target_message_sender_id": self.quoted_author,
            "target_message_sender_nickname": "引用作者",
            "target_message_sender_cardname": f"UID {self.quoted_uid}",
            "target_message_content": f"#{self.quoted_uid}刻晴面板 @{self.peer}",
        }
        if host:
            return {"type": "reply", "data": "-60002", **metadata}
        return {"type": "reply", "data": {"target_message_id": "-60002", **metadata}}

    def event(self, command: str, *extra: dict) -> dict:
        return {
            "platform": "qq",
            "stream_id": "synthetic",
            "text": command,
            "message": {
                "platform": "qq",
                "account_id": self.bot,
                "message_id": "60001",
                "message_info": {
                    "user_info": {"user_id": self.sender, "user_cardname": "请求者"},
                    "group_info": {"group_id": self.group},
                },
                "raw_message": {
                    "type": "seglist",
                    "data": [*extra, {"type": "text", "data": command}],
                },
                "processed_plain_text": "[reply]" + command,
            },
        }

    async def invoke(self, component: str, event: dict):
        declared = self.components[component]
        return await asyncio.wait_for(
            getattr(self.plugin, declared["metadata"]["handler_name"])(**event),
            timeout=2,
        )

    async def drain(self) -> None:
        await asyncio.wait_for(
            asyncio.gather(*self.plugin.inbox_tasks.values()), timeout=5
        )

    async def test_reply_never_supplies_a_panel_uid_and_explicit_text_precedes_at(self):
        self.assertEqual(self.components["profile_command"]["name"], "yunzai_profile")
        role = {"game": "gs", "id": "10000042", "name": "刻晴"}
        with (
            patch.object(self.game, "calc", new=AsyncMock(return_value=role)),
            patch.object(
                self.game, "ready_profile", new=AsyncMock(return_value={"id": 10000042})
            ) as lookup,
        ):
            for host in (False, True):
                for command, mention, uid in (
                    ("#刻晴面板", self.peer, self.peer_uid),
                    ("#刻晴面板", None, self.own_uid),
                    (f"#刻晴面板 {self.explicit_uid}", self.peer, self.explicit_uid),
                ):
                    with self.subTest(host=host, command=command, mention=mention):
                        extras = [self.quote(host=host)]
                        if mention:
                            extras.append(self.at(mention))
                        lookup.reset_mock()
                        event = self.event(command, *extras)
                        self.assertEqual(
                            await self.invoke("profile_command", event), (True, None, 2)
                        )
                        await self.drain()
                        lookup.assert_awaited_once_with("gs", uid, "10000042")
                        self.assertEqual(self.deliver.await_args.args[0], self.context)

    async def test_only_bot_mention_uses_sender_and_queues_one_panel(self):
        role = {"game": "gs", "id": "10000042", "name": "刻晴"}
        bot_owner = replace(self.context, data_user=self.bot).owner
        self.game.store.bind(bot_owner, "gs", "100000006")
        with (
            patch.object(self.game, "calc", new=AsyncMock(return_value=role)),
            patch.object(
                self.game, "ready_profile", new=AsyncMock(return_value={"id": 10000042})
            ) as lookup,
        ):
            for text, mentions, uid in (
                ("#刻晴面板", [self.bot], self.own_uid),
                ("#刻晴面板", [self.peer, self.bot], self.peer_uid),
                (f"#刻晴面板 {self.explicit_uid}", [self.peer, self.bot], self.explicit_uid),
            ):
                with self.subTest(mentions=mentions, text=text):
                    lookup.reset_mock()
                    self.deliver.reset_mock()
                    event = self.event(text, *(self.at(user) for user in mentions))
                    self.assertEqual(await self.invoke("followup", event), {"action": "abort"})
                    self.deliver.assert_not_awaited()
                    await self.drain()
                    lookup.assert_awaited_once_with("gs", uid, "10000042")
                    self.deliver.assert_awaited_once()

    async def test_public_exploration_prefers_explicit_at_and_returns_before_fetch(
        self,
    ):
        self.assertEqual(
            self.components["chronicle_command"]["name"], "yunzai_chronicle"
        )
        started, release = asyncio.Event(), asyncio.Event()

        async def fetch(*args, **kwargs):
            started.set()
            await release.wait()
            return {}

        client = SimpleNamespace(
            default_game="fixture", request_game_record=AsyncMock(side_effect=fetch)
        )
        event = self.event(
            f"#探索 {self.explicit_uid}", self.quote(host=True), self.at(self.peer)
        )
        with patch.object(
            self.game.public_queries, "client", return_value=client
        ) as public:
            try:
                self.assertEqual(
                    await self.invoke("chronicle_command", event), (True, None, 2)
                )
                await asyncio.wait_for(started.wait(), timeout=2)
                public.assert_called_once_with(self.context, self.peer_uid)
                self.deliver.assert_not_awaited()
            finally:
                release.set()
            await self.drain()
        self.assertEqual(
            self.deliver.await_args.args[1], "暂无角色战绩，请检查数据公开设置"
        )

    async def test_panel_list_uses_current_binding_and_unbound_at_has_no_fallback(self):
        with patch.object(
            self.game, "profile_list", new=AsyncMock(return_value="列表")
        ) as report:
            for user in (self.peer, self.unbound):
                event = self.event("#面板列表", self.quote(host=True), self.at(user))
                self.assertEqual(
                    await self.invoke("followup", event), {"action": "abort"}
                )
                await self.drain()
                if user == self.peer:
                    self.assertEqual(
                        report.await_args.args[:3], (self.context, "gs", self.peer_uid)
                    )
                else:
                    self.assertEqual(
                        self.deliver.await_args.args[1], "对方尚未绑定该游戏的UID"
                    )
            report.assert_awaited_once()

    async def test_change_receives_at_context_and_does_not_wait_for_render(self):
        started, release = asyncio.Event(), asyncio.Event()
        command = f"UID:{self.explicit_uid}刻晴伤害12换UID:{self.peer_uid}胡桃花"
        spec = {
            "game": "gs",
            "uid": self.explicit_uid,
            "char": "刻晴",
            "change": {"arti1": {"uid": self.peer_uid}},
        }

        async def slow_delivery(*args):
            started.set()
            await release.wait()

        self.deliver.side_effect = slow_delivery
        with (
            patch.object(
                self.game, "parse_profile_change", new=AsyncMock(return_value=spec)
            ) as parse,
            patch.object(
                self.game, "profile", new=AsyncMock(return_value="合成面板")
            ) as work,
        ):
            event = self.event(
                "#" + command, self.quote(host=False), self.at(self.peer)
            )
            try:
                self.assertEqual(
                    await self.invoke("followup", event), {"action": "abort"}
                )
                await asyncio.wait_for(started.wait(), timeout=2)
                parse.assert_awaited_once_with("gs", command, aliases={"gs": {}, "sr": {}})
                self.assertEqual(
                    work.await_args.args[:3], (self.context, "gs", command)
                )
                self.assertEqual(work.await_args.kwargs["mentioned_user"], self.peer)
                self.assertEqual(work.await_args.kwargs["change_spec"], spec)
                self.assertEqual(work.await_args.kwargs["sender_card"], "请求者")
            finally:
                release.set()
            await self.drain()

    async def test_known_change_aborts_before_authoritative_parser_returns(self):
        started, release = asyncio.Event(), asyncio.Event()
        aliases = {"gs": {"实验角色": "刻晴"}, "sr": {}}
        self.game.store.alias("account:" + self.bot, "gs", "实验角色", "刻晴")

        async def blocked_parse(game, cmd, *, aliases):
            started.set()
            await release.wait()
            return {"game": game, "uid": "", "char": "刻晴", "change": {"cons": 0}}

        with (
            patch.object(self.game, "parse_profile_change", new=AsyncMock(side_effect=blocked_parse)) as parse,
            patch.object(self.game, "calc", new=AsyncMock(return_value=None)),
        ):
            event = self.event("#实验角色面板换0命", self.at(self.peer))
            try:
                self.assertEqual(await self.invoke("followup", event), {"action": "abort"})
                await asyncio.wait_for(started.wait(), timeout=2)
                self.deliver.assert_not_awaited()
                parse.assert_awaited_once_with("gs", "实验角色面板换0命", aliases=aliases)
            finally:
                release.set()
            await self.drain()
            self.deliver.assert_awaited_once()

    async def test_unknown_and_failed_changes_leave_cooldowns_available(self):
        self.plugin.legacy_groups[self.bot] = {
            self.group: {"groupCD": 1000, "singleCD": 1000}
        }
        event = self.event("#刻晴面板换今天吃什么", self.at(self.peer))
        with (
            patch.object(
                self.game, "parse_profile_change",
                new=AsyncMock(side_effect=[None, RuntimeError("synthetic")]),
            ) as parse,
            patch.object(self.game, "profile", new=AsyncMock(return_value="合成面板")),
        ):
            for component, expected in (
                ("followup", {"action": "continue"}),
                ("profile_command", (False, None, 0)),
            ):
                self.assertEqual(await self.invoke(component, event), expected)
                self.assertEqual(self.plugin.command_cooldowns, {})
            self.assertEqual(parse.await_count, 2)
            self.deliver.assert_not_awaited()
            with patch.object(
                self.game.store, "character_aliases", side_effect=RuntimeError("synthetic")
            ):
                self.assertEqual(
                    await self.invoke("profile_command", self.event("#刻晴面板换0命")),
                    (False, None, 0),
                )
                self.assertEqual(self.plugin.command_cooldowns, {})
            self.assertEqual(
                await self.invoke("profile_command", self.event("#刻晴面板换0命")),
                (True, None, 2),
            )
            self.assertEqual(
                self.plugin.command_cooldowns.keys(),
                {(self.bot, self.group), (self.bot, (self.group, self.sender))},
            )
            await self.drain()

    async def test_parallel_changes_recheck_each_cooldown_at_claim(self):
        for setting in ("groupCD", "singleCD"):
            with self.subTest(setting=setting):
                self.plugin.command_cooldowns.clear()
                self.plugin.legacy_groups[self.bot] = {self.group: {setting: 1000}}
                both_parsing, release = asyncio.Event(), asyncio.Event()
                count = 0

                async def blocked_parse(*args, **kwargs):
                    nonlocal count
                    count += 1
                    if count == 2:
                        both_parsing.set()
                    await release.wait()
                    return {"game": "gs", "change": {"weapon": "西风剑"}}

                first, second = (self.event("#刻晴面板换西风剑") for _ in range(2))
                if setting == "groupCD":
                    second["message"]["message_info"]["user_info"]["user_id"] = self.peer
                with (
                    patch.object(self.game, "parse_profile_change", new=AsyncMock(side_effect=blocked_parse)),
                    patch.object(self.game, "profile", new=AsyncMock(return_value="合成面板")) as work,
                ):
                    tasks = [
                        asyncio.create_task(self.invoke("profile_command", event))
                        for event in (first, second)
                    ]
                    try:
                        await asyncio.wait_for(both_parsing.wait(), timeout=2)
                        self.assertEqual(self.plugin.command_cooldowns, {})
                    finally:
                        release.set()
                        results = await asyncio.gather(*tasks)
                    self.assertCountEqual(results, [(True, None, 2), (False, None, 0)])
                    await self.drain()
                    work.assert_awaited_once()

    async def test_group_gate_pilot_and_unrelated_messages_leave_routes_untouched(self):
        query = self.event("#刻晴面板", self.quote(host=True), self.at(self.peer))
        self.plugin.legacy_groups[self.bot] = {
            self.group: {"onlyReplyAt": 1, "botAlias": ["麦麦"]}
        }
        with (
            patch.object(
                self.game, "profile", new=AsyncMock(return_value="面板")
            ) as profile,
            patch.object(
                self.game, "parse_profile_change", new=AsyncMock(return_value=None)
            ) as parse,
        ):
            for component in ("followup", "profile_command"):
                expected = (
                    {"action": "continue"}
                    if component == "followup"
                    else (False, None, 0)
                )
                self.assertEqual(await self.invoke(component, query), expected)
            self.assertEqual(
                await self.invoke(
                    "profile_command", self.event("#刻晴面板换0命", self.at(self.peer))
                ),
                (False, None, 0),
            )
            parse.assert_not_awaited()
            profile.assert_not_awaited()
            with patch.dict(
                os.environ,
                {
                    "YUNZAI_HELP_PILOT_GROUP": self.group,
                    "YUNZAI_PANEL_PILOT_ACCOUNT": self.bot,
                    "YUNZAI_PANEL_PILOT_COMMAND": "#刻晴面板",
                },
            ):
                self.plugin.config.groups = [self.group]
                self.assertEqual(
                    await self.invoke("followup", query), {"action": "continue"}
                )
                self.assertEqual(
                    await self.invoke("profile_command", query), (False, None, 0)
                )
            self.plugin.legacy_groups[self.bot] = {}
            for words in ("今天天气不错", "#不认识的角色面板", "#普通聊天换衣服"):
                with self.subTest(words=words):
                    self.assertEqual(
                        await self.invoke(
                            "followup", self.event(words, self.quote(host=True))
                        ),
                        {"action": "continue"},
                    )
            await self.drain()
            profile.assert_not_awaited()
            self.deliver.assert_not_awaited()

    async def test_active_phrase_draft_gets_the_message_without_a_role_query(self):
        self.assertEqual(
            await self.invoke("followup", self.event("#添加测试词条")),
            {"action": "abort"},
        )
        draft = self.plugin.chat_tools.drafts[self.context.conversation]
        event = self.event("#刻晴面板", self.quote(host=True), self.at(self.peer))
        with patch.object(self.game, "profile", new=AsyncMock()) as profile:
            self.assertEqual(
                await self.invoke("profile_command", event), (False, None, 0)
            )
            self.assertEqual(await self.invoke("followup", event), {"action": "abort"})
            await self.drain()
            profile.assert_not_awaited()
        self.assertIs(self.plugin.chat_tools.drafts[self.context.conversation], draft)
        self.assertGreater(draft.expires, time.monotonic())
        self.assertIn({"type": "text", "data": {"text": "#刻晴面板"}}, draft.parts)
