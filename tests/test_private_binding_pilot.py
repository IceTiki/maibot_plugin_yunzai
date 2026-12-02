"""Verify the strict single-QQ private binding route through the SDK hook."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths
from plugin import create_plugin
from yunzai.transport import Target


BOT = "23456"
USER = "12345"
COOKIE = "login_uid=1; ltoken_v2=test-only; cookie_token_v2=test-only"


class PrivateBindingPilotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name)
        environment = patch.dict("os.environ", {"YUNZAI_PANEL_PILOT_ACCOUNT": BOT})
        environment.start()
        self.addCleanup(environment.stop)
        self.plugin = create_plugin()
        self.config = {
            "plugin": {"enabled": True, "config_version": "0.1.0"},
            "help_pilot": True,
            "private_enabled": False,
        }
        self.plugin.set_plugin_config(self.config)
        self.plugin._set_context(
            PluginContext("tiki.yunzai", paths=PluginPaths(path, path))
        )
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)
        self.plugin.deliver = AsyncMock()

    def enable(self) -> None:
        self.plugin.set_plugin_config(
            self.config | {"private_binding_pilot_user": USER}
        )

    def event(
        self,
        text: str,
        *,
        user: str = USER,
        account: str = BOT,
        group: str = "",
        scope: str = "",
        raw_text_only: bool = True,
    ) -> dict:
        return {
            "platform": "qq",
            "group_id": group,
            "user_id": user,
            "message": {
                "account_id": account,
                "scope": scope,
                "message_info": {
                    "additional_config": {"snowluma_onebot_text_only": raw_text_only},
                },
                "raw_message": [{"type": "text", "data": {"text": text}}],
            },
        }

    async def drain(self) -> None:
        await asyncio.gather(*self.plugin.inbox_tasks.values())

    async def test_default_closed_and_exact_route(self) -> None:
        self.assertEqual(
            await self.plugin.followup(**self.event("#绑定CK")),
            {"action": "continue"},
        )
        self.enable()
        cases = [
            self.event("#绑定CK", user="34567"),
            self.event("#绑定CK", account="34567"),
            self.event("#绑定CK", group="45678"),
            self.event("#绑定CK", raw_text_only=False),
            self.event("#绑定CK "),
            self.event("#检查CK"),
            self.event("#国际服绑定CK"),
        ]
        for event in cases:
            with self.subTest(event=event):
                self.assertEqual(
                    await self.plugin.followup(**event), {"action": "continue"}
                )
        self.assertFalse(self.plugin.game.pending)
        self.plugin.deliver.assert_not_awaited()

    async def test_credential_without_session_is_blocked_with_fixed_reply(self) -> None:
        self.enable()
        with patch("plugin.bind_game_roles", new=AsyncMock()) as bind:
            for event in (
                self.event(COOKIE),
                self.event("Cookie: cookie_token_v2=test-only", raw_text_only=False),
            ):
                self.assertEqual(
                    await self.plugin.followup(**event), {"action": "abort"}
                )
            await self.drain()
            bind.assert_not_awaited()
        replies = [call.args[1] for call in self.plugin.deliver.await_args_list]
        self.assertEqual(
            replies, ["请先发送【#绑定CK】，收到提示后再发送本人 Cookie。"] * 2
        )

    async def test_live_session_binds_once_without_chat_processing(self) -> None:
        self.enable()
        event = self.event("#绑定CK")
        target = Target.read(event)
        with (
            patch(
                "plugin.bind_game_roles",
                new=AsyncMock(return_value={"gs": ["100000001"]}),
            ) as bind,
            patch.object(self.plugin.status, "record") as record,
        ):
            self.assertEqual(await self.plugin.followup(**event), {"action": "abort"})
            incomplete = self.event("login_uid=1; ltoken_v2=test-only")
            self.assertEqual(
                await self.plugin.followup(**incomplete), {"action": "abort"}
            )
            self.assertEqual(
                await self.plugin.followup(**self.event("你好")), {"action": "continue"}
            )
            self.assertEqual(
                await self.plugin.followup(**self.event(COOKIE, scope="other")),
                {"action": "abort"},
            )
            credentials = self.event(COOKIE)
            self.assertEqual(
                await self.plugin.followup(**credentials), {"action": "abort"}
            )
            self.assertEqual(
                await self.plugin.followup(**credentials), {"action": "abort"}
            )
            await self.drain()
            bind.assert_awaited_once_with(
                self.plugin.game.vault, target.owner, COOKIE, False
            )
            record.assert_not_called()
        replies = self.plugin.deliver.await_args_list
        local_replies = [call.args[1] for call in replies if not call.args[0].scope]
        other_replies = [
            call.args[1] for call in replies if call.args[0].scope == "other"
        ]
        self.assertIn("获取教程", local_replies[0])
        self.assertIn("不完整", local_replies[1])
        self.assertIn("绑定Cookie成功", local_replies[2])
        self.assertIn("请先发送", local_replies[-1])
        self.assertEqual(
            other_replies, ["请先发送【#绑定CK】，收到提示后再发送本人 Cookie。"]
        )
        self.assertFalse(self.plugin.game.pending)

    async def test_expired_session_blocks_input_without_binding(self) -> None:
        self.enable()
        event = self.event("#绑定CK")
        self.assertEqual(await self.plugin.followup(**event), {"action": "abort"})
        target = Target.read(event)
        self.plugin.game.pending[target.conversation].expires = -1
        with patch("plugin.bind_game_roles", new=AsyncMock()) as bind:
            self.assertEqual(
                await self.plugin.followup(**self.event(COOKIE)),
                {"action": "abort"},
            )
            await self.drain()
            bind.assert_not_awaited()
        self.assertFalse(self.plugin.game.pending)
