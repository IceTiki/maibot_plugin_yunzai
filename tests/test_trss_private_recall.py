"""Synthetic hook events for TRSS private restrictions and owner recall."""

import asyncio
import base64
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, call, patch

import test_core
from maibot_yunzai_services import chat_tools
from yunzai.transport import Target


class PrivateRecallTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_core.EntryTests.asyncSetUp

    async def on_message(self, **message):
        return await self.plugin.followup(
            **{**self.event, "message": {**self.event["message"], **message}}
        )

    async def drain(self):
        await asyncio.gather(*self.plugin.inbox_tasks.values())

    async def test_unsolicited_file_and_private_poke_cooldown(self):
        self.plugin.config.disable_private = True
        target = Target.read(self.event)

        async def attachment(name):
            return await self.on_message(
                is_notify=True,
                additional_config={"napcat_notice_type": "offline_file"},
                raw_message=[{"type": "file", "data": {"name": name}}],
            )

        self.assertEqual(await attachment("report.xlsx"), {"action": "continue"})
        self.assertEqual(await attachment("report.zip"), {"action": "abort"})
        self.assertEqual(await attachment("report.png"), {"action": "abort"})
        self.ctx.send.text.assert_not_awaited()
        await self.drain()
        self.assertEqual(self.ctx.send.text.await_count, 1)
        for _ in range(2):
            result = await self.on_message(
                is_notify=True,
                additional_config={
                    "napcat_notice_type": "notify",
                    "napcat_notice_sub_type": "poke",
                    "napcat_notice_payload": {"target_id": target.account},
                },
            )
            self.assertEqual(result, {"action": "abort"})
        await self.drain()
        self.assertEqual(self.ctx.send.text.await_count, 3)
        self.plugin.config.owners = [target.user]
        self.assertEqual(await attachment("report.zip"), {"action": "continue"})

    async def test_owner_recall_precedes_active_session_and_uses_explicit_reply(self):
        target = Target.read(self.event)
        self.plugin.game.expect(target, "file", "gs")
        message = {
            "message_info": {"message_id": "101", "reply_id": "-102"},
            "raw_message": [
                {"type": "reply", "data": {"id": "103"}},
                {"type": "text", "data": "#撤回"},
            ],
        }
        self.assertEqual(await self.on_message(**message), {"action": "continue"})
        self.ctx.api.call.assert_not_awaited()
        self.plugin.config.owners = [target.user]
        self.ctx.api.call.return_value = {"retcode": 0}
        self.assertEqual(await self.on_message(**message), {"action": "abort"})
        self.ctx.api.call.assert_not_awaited()
        await self.drain()
        self.assertEqual(
            [call.kwargs["message_id"] for call in self.ctx.api.call.await_args_list],
            ["101", "-102"],
        )
        self.assertEqual(self.plugin.game.pending[target.conversation].kind, "file")

    async def test_delayed_recall_logs_adapter_refusal_once_without_payload(self):
        target = Target.read(self.event)
        parts = [{"type": "text", "data": {"text": "合成消息"}}]
        fake_timer = SimpleNamespace(create_task=asyncio.create_task, sleep=AsyncMock())
        for response in (
            {"retcode": 1200, "message": "synthetic refusal detail"},
            None,
            {"retcode": 0},
        ):
            with self.subTest(response=response):
                self.ctx.api.call.reset_mock()
                fake_timer.sleep.reset_mock()
                self.ctx.api.call.side_effect = [
                    {"retcode": 0, "data": {"message_id": 321}},
                    response,
                ]
                with (
                    patch.object(chat_tools, "asyncio", fake_timer),
                    patch.object(self.ctx.logger, "warning") as warning,
                ):
                    self.assertEqual(
                        await self.plugin.chat_tools.send_parts(
                            self.plugin, target, parts, delay=5
                        ),
                        "321",
                    )
                    await asyncio.gather(*self.plugin.chat_tools.recalls)
                fake_timer.sleep.assert_awaited_once_with(5)
                self.assertEqual(
                    self.ctx.api.call.await_args_list,
                    [
                        call(
                            chat_tools.API + "message.send_private_msg",
                            params={"user_id": target.user, "message": parts},
                        ),
                        call(chat_tools.API + "message.delete_msg", message_id=321),
                    ],
                )
                if response == {"retcode": 0}:
                    warning.assert_not_called()
                else:
                    warning.assert_called_once_with("延时撤回失败 %s", "ValueError")

    async def test_repeat_owner_can_continue_across_chats_with_media(self):
        plugin = self.plugin
        target = Target.read(self.event)
        command = [{"type": "text", "data": "#复读"}]
        self.assertEqual(
            await self.on_message(raw_message=command), {"action": "continue"}
        )
        plugin.config.owners = [target.user]
        self.assertEqual(
            await self.on_message(raw_message=command), {"action": "abort"}
        )
        self.ctx.send.text.assert_not_awaited()
        await self.drain()
        self.assertEqual(self.ctx.send.text.await_args.args[0], "请发送要复读的内容")
        media = [
            {"type": "record", "binary_data_base64": "AQID"},
            {"type": "face", "data": {"id": "14"}},
        ]
        event = {
            **self.event,
            "group_id": "100",
            "message": {**self.event["message"], "raw_message": media},
        }
        with patch.object(plugin.chat_tools, "send_parts", new=AsyncMock()) as send:
            self.assertEqual(await plugin.followup(**event), {"action": "abort"})
            send.assert_not_awaited()
            await self.drain()
            self.assertEqual(send.await_args.args[1].group, "100")
            self.assertEqual(
                send.await_args.args[2:],
                (
                    [
                        {"type": "record", "data": {"file": "base64://AQID"}},
                        {"type": "face", "data": {"id": "14"}},
                    ],
                    5,
                ),
            )

    async def test_repeat_expires_with_prompt(self):
        plugin = self.plugin
        target = Target.read(self.event)
        plugin.config.owners = [target.user]
        self.assertEqual(chat_tools.REPEAT_TIMEOUT, 120)
        with patch.object(chat_tools, "REPEAT_TIMEOUT", 0):
            self.assertEqual(
                await self.on_message(
                    raw_message=[{"type": "text", "data": "#复读"}],
                ),
                {"action": "abort"},
            )
            await plugin.chat_tools.repeat_timeouts[target.owner]
        await self.drain()
        self.assertEqual(
            [call.args[0] for call in self.ctx.send.text.await_args_list],
            ["请发送要复读的内容", "操作超时已取消"],
        )
        self.assertEqual(
            await self.on_message(
                raw_message=[{"type": "text", "data": "已经超时"}],
            ),
            {"action": "continue"},
        )

    async def test_public_version_labels_package_and_compatible_host(self):
        result = await self.plugin.admin_command(**self.event, text="#版本")
        self.assertTrue(result[0])
        self.ctx.send.image.assert_not_awaited()
        await self.drain()
        self.ctx.send.text.assert_not_awaited()
        image = base64.b64decode(self.ctx.send.image.await_args.args[0])
        self.assertEqual(image[:8], b"\x89PNG\r\n\x1a\n")
        self.assertGreater(len(image), 10_000)

    async def test_public_version_falls_back_to_labeled_package_text(self):
        with patch("plugin.render_miao", side_effect=OSError("missing Chromium")):
            result = await self.plugin.admin_command(**self.event, text="#版本")
            self.assertTrue(result[0])
            self.ctx.send.text.assert_not_awaited()
            await self.drain()
        text = self.ctx.send.text.await_args.args[0]
        self.assertIn("麦麦云崽 0.1.0", text)
        self.assertIn("MaiBot 兼容版本 1.3.18", text)
        self.assertIn("固定喵喵规则 2.5.20", text)
        self.assertNotIn("TRSS-Yunzai", text)
