"""Exercise the account commands through the SDK and the follow-up hook."""

import asyncio
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths
from genshin import Game
from plugin import COMMANDS, create_plugin
from yunzai.transport import Target


class CookieFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name)
        self.plugin = create_plugin()
        self.plugin.set_plugin_config(
            {"plugin": {"enabled": True, "config_version": "0.1.0"}}
        )
        self.plugin._set_context(
            PluginContext("tiki.yunzai", paths=PluginPaths(path, path))
        )
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)
        self.send = AsyncMock()
        self.plugin.deliver = self.send
        self.event = {
            "platform": "qq",
            "user_id": "12345",
            "stream_id": "private",
            "message": {"account_id": "bot", "user_info": {"user_id": "12345"}},
        }
        self.target = Target.read(self.event)
        self.guide = "https://docs.qq.com/doc/DUWNVQVFTU3liTVlO"

    async def command(self, text: str, **overrides) -> None:
        self.assertIsNotNone(re.fullmatch(COMMANDS["account"], text))
        result = await self.plugin.account_command(
            text=text, **(self.event | overrides)
        )
        self.assertEqual(result, (True, None, 2))

    async def input_text(self, text: str, **overrides) -> None:
        message = self.event["message"] | {
            "raw_message": [{"type": "text", "data": text}]
        }
        result = await self.plugin.followup(
            **(self.event | overrides | {"message": message})
        )
        self.assertEqual(result, {"action": "abort"})

    async def replies(self) -> list[str]:
        await asyncio.gather(*self.plugin.inbox_tasks.values())
        messages = [call.args[1] for call in self.send.await_args_list]
        self.send.reset_mock()
        return messages

    async def test_prompts_and_group_warning(self) -> None:
        for text in ("体力帮助", "CK帮助", "#Cookie帮助", "#Cookie帮助教程"):
            await self.command(text)
        await self.command("#绑定CK", group_id="100")
        warning = AsyncMock(side_effect=self.send)
        with patch.object(self.plugin, "_mention_sender", warning):
            await self.input_text("ltuid=1; ltoken=test-only", group_id="100")
            self.send.assert_not_awaited()
            replies = await self.replies()
        self.assertEqual(warning.await_args.args[0].user, self.target.user)
        self.assertEqual(
            replies,
            [
                f"Cookie绑定配置教程：{self.guide}\n获取Cookie后【私聊发送】进行绑定",
            ]
            * 4
            + [
                f"请【私聊】发送米游社Cookie，获取教程：\n{self.guide}",
                "请私聊发送Cookie",
            ],
        )
        self.assertFalse(self.plugin.game.pending)

    async def test_matching_outer_quotes_preserve_the_cookie_fields(self) -> None:
        header = 'ltoken=sample; cookie_token=sample; other="value"; ltuid=1'
        for quote in ("'", '"'):
            with self.subTest(quote=quote), patch(
                "plugin.bind_game_roles", new=AsyncMock(return_value={"gs": ["100000001"]})
            ) as auth:
                await self.command("#绑定CK")
                await self.input_text(quote + header + quote)
                await self.replies()
                auth.assert_awaited_once_with(
                    self.plugin.game.vault, self.target.owner, header, False
                )

    async def test_rapid_private_retry_keeps_region_and_reply_order(self) -> None:
        await self.command("#国际服绑定Cookie")
        session = self.plugin.game.pending[self.target.conversation]
        self.assertEqual(session.kind, "cookie-os")
        await self.input_text("_MHYUUID=test-only; ltoken_v2=")
        self.assertIs(self.plugin.game.pending[self.target.conversation], session)
        await self.input_text("login_uid=1; ltoken_v2=test-only")
        self.assertIs(self.plugin.game.pending[self.target.conversation], session)
        complete = "_MHYUUID=test-only; login_uid=1; ltoken_v2=test-only; cookie_token_v2=test-only"
        roles = {"gs": ["100000001"], "sr": ["800000001"]}
        with patch("plugin.bind_game_roles", new=AsyncMock(return_value=roles)) as auth:
            await self.input_text(complete)
            auth.assert_not_awaited()
            self.send.assert_not_awaited()
            *messages, guide = await self.replies()
            self.assertEqual(
                messages,
                [
                    f"请【私聊】发送米游社Cookie，获取教程：\n{self.guide}",
                    "绑定Cookie失败\n请先【登录米游社】或【登录通行证】再获取Cookie",
                    "发送Cookie不完整\n请退出米游社【重新登录】，刷新完整Cookie",
                    "绑定Cookie成功\n【原神】:100000001\n【星穹铁道】:800000001",
                ],
            )
            self.assertEqual(guide.summary, "绑定成功：使用命令说明")
            self.assertIn("【*星琼统计】星琼统计数据", guide.messages[0])
            self.assertNotIn("绝区零", guide.messages[0])
            auth.assert_awaited_once_with(
                self.plugin.game.vault, self.target.owner, complete, True
            )
        self.assertFalse(self.plugin.game.pending)

    async def test_expired_public_session_and_disabled_binding(self) -> None:
        self.plugin.game.expect(self.target, "cookie-public", "gs")
        self.plugin.game.pending[self.target.conversation].expires = 0
        with patch("plugin.bind_game_roles", new=AsyncMock()) as auth:
            await self.input_text("ltuid=1; ltoken=test-only")
            self.assertEqual(await self.replies(), ["绑定会话已过期，请重新发起指令。"])
            self.plugin.legacy_groups["bot"] = {"default": {"disable": ["用户绑定"]}}
            await self.input_text("ltuid=1; ltoken=test-only")
            self.assertEqual(await self.replies(), [])
            auth.assert_not_awaited()

    async def test_status_and_deletion_match_selected_uid(self) -> None:
        uid = "100000001"
        self.plugin.game.store.bind(self.target.owner, "sr", uid)
        for text in ("星铁我的CK", "#星铁检查Cookie状态", "星铁删除CK"):
            await self.command(text)
        self.assertEqual(
            await self.replies(),
            [
                "当前尚未绑定Cookie",
                f"\n未绑定CK，当前绑定uid：{uid}",
                f"删除失败：当前的UID{uid}无CK信息",
            ],
        )
        self.plugin.game.vault.save(self.target.owner, "sr", uid, "cn", "fixture=local")
        await self.command("星铁删除CK")
        await self.command("星铁删除CK")
        self.assertEqual(
            await self.replies(),
            [f"绑定Cookie已删除\nUID：{uid}", f"删除失败：当前的UID{uid}无CK信息"],
        )

    async def test_three_game_roles_keep_selection_and_private_status(self) -> None:
        owner = self.target.owner
        vault = self.plugin.game.vault
        self.plugin.game.store.bind(owner, "gs", "100000002")
        accounts = [
            SimpleNamespace(game=game, uid=uid)
            for game, uid in (
                (Game.GENSHIN, 100000001),
                (Game.GENSHIN, 100000002),
                (Game.STARRAIL, 100000003),
                (Game.ZZZ, 100000004),
                (Game.ZZZ, 100000004),
            )
        ]
        get_accounts = AsyncMock(return_value=accounts)
        with patch(
            "genshin.Client",
            return_value=SimpleNamespace(get_game_accounts=get_accounts),
        ):
            await self.input_text("ltuid=1; ltoken=test-only; cookie_token=test-only")
            success, guide = await self.replies()
            self.assertEqual(
                success,
                "绑定Cookie成功\n【原神】:100000001, 100000002\n【星穹铁道】:100000003\n【绝区零】:100000004",
            )
            self.assertIn("【%电量】查询当前电量", guide.messages[0])
            await self.command("#我的CK")
            await self.command("#星铁我的Cookie")
            await self.command("绝区零我的CK")
            await self.command("# 检查检查CK状态状态")
            await self.command("#我的CK", group_id="100")
            await self.command("#检查CK", group_id="100")
            gs, sr, zzz, status, group_my, group_status = await self.replies()
            self.assertEqual(
                [gs, sr, zzz],
                [
                    f"当前绑定Cookie\nuid：{uid}"
                    for uid in ("100000002", "100000003", "100000004")
                ],
            )
            self.assertIn("☑UID 100000002：有效", status)
            self.assertIn("当前生效uid：100000002", status)
            self.assertEqual([group_my, group_status], ["请私聊查看"] * 2)
            self.assertEqual(get_accounts.await_count, 3)
        self.plugin.config.owners = ["99"]
        await self.command("#删除CK", user_id="99", message={"account_id": "bot"})
        self.assertEqual(await self.replies(), ["删除失败：当前尚未绑定Cookie"])
        await self.command("#删除CK")
        self.assertEqual(await self.replies(), ["绑定Cookie已删除\nUID：100000002"])
        self.assertEqual(vault.uids(owner, "gs"), ["100000001"])
        self.assertEqual(self.plugin.game.store.bindings(owner, "gs")[0], "100000002")
