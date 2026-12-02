"""Verify the fixed account-list template inputs honor the resolved data owner."""

import asyncio
import tempfile
import time
import unittest
from io import BytesIO
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from PIL import Image
from maibot_sdk.context import PluginContext, PluginPaths

import plugin
from yunzai.game import Game
from yunzai.hoyo import Vault
from yunzai.media import render_miao
from yunzai.store import Store
from yunzai.transport import Target
from yunzai.uid_list import uid_list_view


class UidListTests(unittest.TestCase):
    def test_order_selection_ck_and_header_are_independent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "game.sqlite")
            vault = Vault(store)
            requester = Target("qq", "54321", "12345", "11111", "group", "")
            linked = replace(requester, data_user="22222")
            vault.save(linked.owner, "gs", "123456789", "cn", "fixture-cookie")
            vault.save(requester.owner, "gs", "123456788", "cn", "different-cookie")
            store.bind(linked.owner, "gs", "123456788")
            store.bind(linked.owner, "zzz", "223456789")
            store.save_avatars(
                "gs",
                "123456789",
                {"10000042": {"id": 10000042}},
                header={"name": "公开昵称", "level": 60, "face": 10000042},
            )
            with patch.object(vault, "credential") as credential:
                view = uid_list_view(store, linked)
            credential.assert_not_called()
            gs, sr, zzz = view.values["data"]["uids"]
            self.assertEqual(view.mode, "uidList")
            self.assertEqual(gs["uid"], "123456788")
            self.assertEqual(
                [(row["uid"], row["type"]) for row in gs["uidList"]],
                [("123456789", "ck"), ("123456788", "reg")],
            )
            self.assertEqual(gs["uidList"][0]["name"], "公开昵称")
            self.assertEqual(gs["uidList"][0]["level"], 60)
            self.assertEqual(gs["uidList"][0]["faceId"], 10000042)
            self.assertIsNone(gs["uidList"][1]["avatarId"])
            self.assertEqual(sr["uidList"], [])
            self.assertTrue(zzz["uidList"][0]["zzz_banner"])
            self.assertNotIn("fixture-cookie", repr(view))
            with Image.open(BytesIO(render_miao(view))) as image:
                self.assertEqual(image.format, "PNG")
                self.assertEqual(image.width, 450)
                self.assertGreater(image.height, 300)


class UidCommandsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.plugin = plugin.create_plugin()
        self.plugin.set_plugin_config(
            {"plugin": {"enabled": True, "config_version": "0.1.0"}}
        )
        self.plugin._set_context(
            PluginContext("tiki.yunzai", paths=PluginPaths(root, root))
        )
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)
        self.deliver = AsyncMock()
        self.parts = AsyncMock()
        for instance, method, mock in (
            (self.plugin, "deliver", self.deliver),
            (self.plugin.chat_tools, "send_parts", self.parts),
        ):
            override = patch.object(instance, method, mock)
            override.start()
            self.addCleanup(override.stop)

    @staticmethod
    def event(text, *, group="90003", account="90001", user="90002", image=False):
        parts = [{"type": "text", "data": text}]
        if image:
            parts.append({"type": "image", "data": "fixture"})
        return {
            "platform": "qq",
            "stream_id": "fixture",
            "text": text,
            "message": {
                "account_id": account,
                "message_id": "90004",
                "message_info": {
                    "user_info": {"user_id": user},
                    **({"group_info": {"group_id": group}} if group else {}),
                },
                "raw_message": parts,
            },
        }

    async def drain(self):
        await asyncio.gather(*self.plugin.inbox_tasks.values())

    async def test_all_three_group_prompt_retry_and_whole_uid_scope(self):
        p = self.plugin
        for game, label, command, uid in (
            ("gs", "原神", "#绑定uid", "100000001"),
            ("sr", "星铁", "星铁绑定UID", "800000001"),
            ("zzz", "绝区零", "%绑定uid", "10000001"),
        ):
            with self.subTest(game=game):
                self.parts.reset_mock()
                self.deliver.reset_mock()
                event = self.event(command)
                target = Target.read(event)
                self.assertEqual(await p.account_command(**event), (True, None, 2))
                waiting = p.game.pending[target.conversation]
                timer = p.uid_timeouts[target.conversation]
                self.assertEqual(waiting.game, game)
                self.assertAlmostEqual(waiting.expires - time.monotonic(), 120, delta=1)
                self.assertEqual(
                    await p.followup(**self.event("UID:" + uid, group="90005")),
                    {"action": "continue"},
                )
                for bad in (
                    self.event("UID:" + uid),
                    self.event(uid, image=True),
                    self.event(uid[0] + "０" * (len(uid) - 1)),
                ):
                    self.assertEqual(await p.followup(**bad), {"action": "abort"})
                    self.assertIs(p.game.pending[target.conversation], waiting)
                    self.assertIs(p.uid_timeouts[target.conversation], timer)
                self.assertEqual(
                    await p.followup(**self.event(uid)), {"action": "abort"}
                )
                self.assertTrue(timer.cancelled())
                self.assertNotIn(target.conversation, p.uid_timeouts)
                await self.drain()
                texts = [call.args[2] for call in self.parts.await_args_list]
                self.assertEqual(
                    [items[0] for items in texts],
                    [
                        {"type": "at", "data": {"qq": target.user}},
                    ]
                    * 4,
                )
                self.assertEqual(
                    [items[1]["data"]["text"].strip() for items in texts],
                    [
                        f"请发送绑定的{label}uid",
                        f"{label}UID输入错误",
                        f"{label}UID输入错误",
                        f"{label}UID输入错误",
                    ],
                )
                self.assertEqual(p.game.store.bindings(target.owner, game), [uid])
                self.assertEqual(self.deliver.await_args.args[1].mode, "uidList")

    async def test_cross_chat_uses_valid_input_from_same_operator_only(self):
        p = self.plugin
        for command, game, value, receiving_group in (
            ("#绑定uid", "gs", "100000001", ""),
            ("*绑定uid", "sr", "800000001", "90005"),
            ("%绑定uid", "zzz", "10000001", ""),
        ):
            with self.subTest(game=game):
                original = self.event(command)
                target = Target.read(original)
                await p.account_command(**original)
                waiting = p.game.pending[target.conversation]
                timer = p.uid_timeouts[target.conversation]
                for ignored in (
                    self.event("UID:" + value, group=receiving_group),
                    self.event(value, group=receiving_group, image=True),
                    self.event(value, group=receiving_group, user="90006"),
                    self.event(value, group=receiving_group, account="90006"),
                ):
                    self.assertEqual(
                        await p.followup(**ignored), {"action": "continue"}
                    )
                    self.assertIs(p.game.pending[target.conversation], waiting)
                resumed = self.event(value, group=receiving_group)
                self.assertEqual(await p.followup(**resumed), {"action": "abort"})
                self.assertTrue(timer.cancelled())
                self.assertNotIn(target.conversation, p.game.pending)
                await self.drain()
                self.assertEqual(
                    asdict(self.deliver.await_args.args[0]), asdict(Target.read(resumed))
                )
                self.assertEqual(p.game.store.bindings(target.owner, game), [value])

    async def test_cross_chat_does_not_steal_conflicting_or_expired_sessions(self):
        p = self.plugin
        first = self.event("#绑定uid")
        second = self.event("*绑定uid", group="90005")
        await p.account_command(**first)
        await p.account_command(**second)
        receiving = self.event("100000001", group="")
        receiver = Target.read(receiving)
        self.assertEqual(await p.followup(**receiving), {"action": "continue"})
        self.assertEqual(len(p.game.pending), 2)
        await p.followup(**self.event("800000001", group="90005"))
        p.game.expect(receiver, "cookie", "gs")
        self.assertEqual(await p.followup(**receiving), {"action": "continue"})
        self.assertEqual(p.game.pending[receiver.conversation].kind, "cookie")
        origin = Target.read(first)
        self.assertEqual(p.game.pending[origin.conversation].kind, "uid")
        del p.game.pending[receiver.conversation]
        p.game.pending[origin.conversation].expires = time.monotonic() - 1
        self.assertEqual(await p.followup(**receiving), {"action": "continue"})
        await self.drain()
        self.assertEqual(p.game.store.bindings(origin.owner, "gs"), [])

    async def test_timeout_quotes_only_the_pending_conversation(self):
        p = self.plugin
        event = self.event("#绑定uid")
        target = Target.read(event)
        await p.account_command(**event)
        first = p.uid_timeouts[target.conversation]
        await p.account_command(**self.event("%绑定uid"))
        self.assertTrue(first.cancelled())
        current = p.uid_timeouts[target.conversation]
        await self.drain()
        self.parts.reset_mock()
        callback = current._callback
        current.cancel()
        callback()
        self.assertNotIn(target.conversation, p.game.pending)
        await self.drain()
        self.parts.assert_awaited_once()
        self.assertEqual(
            self.parts.await_args.args[2],
            [
                {"type": "reply", "data": {"id": "90004"}},
                {"type": "text", "data": {"text": "操作超时已取消"}},
            ],
        )
        self.assertEqual(
            await p.followup(**self.event("10000001")), {"action": "continue"}
        )
        self.assertEqual(p.game.store.bindings(target.owner, "zzz"), [])

    async def test_three_game_numbering_and_linked_authority_boundary(self):
        store, game = self.plugin.game.store, self.plugin.game
        child = Target.read(self.event("#uid"))
        linked = replace(child, data_user="90009")
        for name, ck, low, high in (
            ("gs", "100000009", "100000001", "100000002"),
            ("sr", "800000009", "800000001", "800000002"),
            ("zzz", "10000009", "10000001", "10000002"),
        ):
            game.vault.save(child.owner, name, ck, "cn", "synthetic-fixture")
            store.bind(child.owner, name, high)
            store.bind(child.owner, name, low)
            store.bind(linked.owner, name, high)
            # The UID is already authorized, so binding it again only changes selection.
            await Game.account(game, child, name, "绑定" + ck)
            self.assertEqual(
                store.numbered_bindings(child.owner, name), [ck, low, high]
            )
            self.assertEqual(store.bindings(child.owner, name)[0], ck)
            with self.assertRaisesRegex(ValueError, "CK对应UID无法直接删除"):
                await game.account(child, name, "删除uid1")
            await game.account(linked, name, "uid2")
            self.assertEqual(store.bindings(linked.owner, name), [high])
            self.assertEqual(store.bindings(child.owner, name)[0], low)
            await game.account(child, name, "删除uid2")
            self.assertEqual(store.bindings(child.owner, name)[0], ck)
            self.assertEqual(store.numbered_bindings(child.owner, name), [ck, high])
