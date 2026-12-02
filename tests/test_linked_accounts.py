"""Synthetic QQ authorization and revocation regressions."""

import asyncio
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths
from plugin import create_plugin
from maibot_yunzai_services.linked_accounts import LinkedAccounts
from maibot_yunzai_services.store import Store
from maibot_yunzai_services.transport import Target


class LinkedAccountsTests(unittest.TestCase):
    def test_pairing_scope_expiry_and_revocation(self):
        with tempfile.TemporaryDirectory() as tmp, patch(
            "maibot_yunzai_services.linked_accounts.time"
        ) as clock:
            linked = LinkedAccounts(Store(Path(tmp) / "links.sqlite"))
            main = Target("qq", "12345", "55555", "", "", "")
            child = replace(main, user="66666")
            visitor = replace(main, user="77777")
            clock.time.return_value = 10_000

            def request():
                return linked.command(child, "绑定主用户[55555]").splitlines()[-1][1:]

            self.assertIn("一年", linked.command(main, "绑定用户"))
            self.assertIn("私聊", linked.command(replace(child, group="999"), "绑定用户"))
            expired = request()
            clock.time.return_value += 300
            self.assertIn("校验失败", linked.command(main, expired))
            confirm = request()
            self.assertIn("切换到主用户", linked.command(visitor, confirm))
            self.assertIn("绑定成功", linked.command(main, confirm))
            self.assertIn("校验失败", linked.command(main, confirm))
            self.assertIn("已完成绑定", linked.command(child, "绑定主用户[55555]"))
            self.assertIn("已有绑定", linked.command(child, "绑定用户"))
            delegated = linked.for_query(child, "account", "2025年星铁星琼统计")
            self.assertEqual(delegated.data_user, main.user)
            self.assertEqual(delegated.user, child.user)
            self.assertFalse(linked.for_query(visitor, "account", "体力").data_user)
            other_bot = replace(child, account="54321")
            self.assertFalse(linked.for_query(other_bot, "account", "体力").data_user)
            for family, command in (
                ("account", "签到"),
                ("account", "我的CK"),
                ("account", "删除uid1"),
                ("account", "原石任务"),
                ("history", "导出记录"),
            ):
                self.assertEqual(linked.for_query(child, family, command), child)
            clock.time.return_value += 365 * 86400 - 1
            self.assertTrue(linked.is_current(delegated))
            clock.time.return_value += 1
            self.assertFalse(linked.is_current(delegated))
            self.assertIn("绑定成功", linked.command(main, request()))
            self.assertIn("已删除1个子用户", linked.command(main, "解绑子用户"))
            self.assertFalse(linked.is_current(delegated))
            self.assertIn("绑定成功", linked.command(main, request()))
            self.assertIn("已经解除", linked.command(child, "解绑主用户"))
            self.assertFalse(linked.is_current(delegated))


class LinkedAccountEntryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name)
        self.ctx = PluginContext("tiki.yunzai", paths=PluginPaths(path, path))
        self.ctx.send.text = AsyncMock(return_value=True)
        self.plugin = create_plugin()
        self.plugin.set_plugin_config({"plugin": {"enabled": True, "config_version": "0.1.0"}})
        self.plugin._set_context(self.ctx)
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)
        self.event = {
            "platform": "qq",
            "user_id": "66666",
            "stream_id": "private",
            "message": {"account_id": "12345"},
        }

    async def test_ck_code_explains_private_personal_flow(self):
        for command in ("#CK代码", "#Cookie代码"):
            self.assertTrue((await self.plugin.account_command(text=command, **self.event))[0])
            text = self.ctx.send.text.await_args.args[0]
            for expected in ("本人", "#绑定CK", "#检查CK", "#国际服绑定CK", "#绑定UID"):
                self.assertIn(expected, text)
            self.assertNotIn("javascript:", text)
        group = {**self.event, "group_id": "99999"}
        self.assertTrue((await self.plugin.account_command(text="#CK代码", **group))[0])
        self.assertIn("请私聊机器人", self.ctx.send.text.await_args.args[0])
        self.assertEqual(self.plugin.game.pending, {})

    async def test_revocation_bounds_queued_and_inflight_queries(self):
        plugin = self.plugin
        linked = plugin.linked_accounts
        child = Target.read(self.event)
        parent = replace(child, user="55555")
        started, release = asyncio.Event(), asyncio.Event()
        owners = []

        def bind():
            challenge = linked.command(child, "绑定主用户[55555]").splitlines()[-1][1:]
            self.assertIn("绑定成功", linked.command(parent, challenge))

        async def account(target, game, cmd):
            owners.append(target.owner)
            started.set()
            await release.wait()
            return "合成共享结果" if target.data_user else "合成本人结果"

        with patch.object(plugin.game, "account", side_effect=account):
            bind()
            await plugin.account_command(text="#体力", **self.event)
            await asyncio.wait_for(started.wait(), timeout=2)
            self.assertIn("已经解除", linked.command(child, "解绑主用户"))
            release.set()
            await asyncio.gather(*plugin.inbox_tasks.values())
            self.ctx.send.text.assert_not_awaited()
            self.assertEqual(owners, [parent.owner])

            bind()
            await plugin.account_command(text="#体力", **self.event)
            self.assertIn("已删除1个子用户", linked.command(parent, "解绑子用户"))
            await asyncio.gather(*plugin.inbox_tasks.values())
            self.assertEqual(owners, [parent.owner, child.owner])
            self.assertEqual(self.ctx.send.text.await_args.args[0], "合成本人结果")
