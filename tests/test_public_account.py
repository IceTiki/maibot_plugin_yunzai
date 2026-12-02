"""Exercise explicit sharing, daily allocation and account admin using synthetic data."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import genshin
from genshin.errors import InvalidCookies
from maibot_sdk.context import PluginContext, PluginPaths
from plugin import create_plugin
from maibot_yunzai_services import public_queries
from maibot_yunzai_services.media import render_miao
from maibot_yunzai_services.transport import Target


class PublicAccountTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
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
        self.plugin.deliver = AsyncMock()
        self.event = {
            "platform": "qq",
            "user_id": "111",
            "stream_id": "private",
            "message": {"account_id": "bot", "user_info": {"user_id": "111"}},
        }
        self.target = Target.read(self.event)
        self.guest = Target("qq", "bot", "222", "", "", "private")
        self.other_bot = Target("qq", "other-bot", "222", "", "", "private")
        self.pool = self.plugin.game.public_queries
        self.vault = self.plugin.game.vault

    async def install(self, user, uid, **kwargs):
        cookie = f"ltuid={uid}; ltoken=fixture{uid}"
        raw = SimpleNamespace(
            get_game_accounts=AsyncMock(
                return_value=[SimpleNamespace(game=genshin.Game.GENSHIN, uid=uid)]
            )
        )
        with patch("genshin.Client", return_value=raw):
            text = await self.pool.configure(user, cookie, **kwargs)
        return text

    async def drain(self):
        await asyncio.gather(*self.plugin.inbox_tasks.values())

    async def test_owner_private_config_invalid_input_and_duplicate(self):
        command = "#配置公共查询CK"
        await self.plugin.account_command(**self.event, text=command)
        self.assertIn("只有主人", self.plugin.deliver.await_args.args[1])
        self.plugin.config.owners = ["111"]
        await self.plugin.account_command(**self.event, text=command, group_id="100")
        self.assertIn("私聊", self.plugin.deliver.await_args.args[1])
        await self.plugin.account_command(**self.event, text=command)
        malformed = self.event["message"] | {
            "raw_message": [{"type": "text", "data": "fixture"}]
        }
        self.assertEqual(
            await self.plugin.followup(**(self.event | {"message": malformed})),
            {"action": "abort"},
        )
        await self.drain()
        self.assertIn("请发送正确", self.plugin.deliver.await_args.args[1])
        self.assertIn(self.target.conversation, self.plugin.game.pending)
        self.assertIn("成功", await self.install(self.target, 100000001))
        self.assertIn("已配置", await self.install(self.target, 100000001))

    async def test_rotates_least_used_reuses_target_and_enforces_total(self):
        await self.install(self.target, 100000001)
        await self.install(self.target, 100000002)
        with (
            patch.object(public_queries, "MAX_CANDIDATE_SCORE", 1),
            patch.object(public_queries, "ESTIMATED_LIMIT", 2),
            patch("genshin.Client") as client,
        ):
            for uid, expected in (
                ("100000010", 100000001),
                ("100000011", 100000002),
                ("100000010", 100000001),
                ("100000012", 100000001),
                ("100000013", 100000002),
            ):
                self.pool.client(self.guest, uid)
                self.assertIn(f"fixture{expected}", client.call_args.kwargs["cookies"])
            self.assertEqual(self.pool.statistics("bot")["used"], 4)
            self.assertEqual(self.pool.statistics("bot")["remaining"], 0)
            with self.assertRaises(public_queries.PublicQuotaError):
                self.pool.client(self.guest, "100000014")
            with self.assertRaises(ValueError):
                self.pool.client(self.other_bot, "100000010")
            self.pool.prune("bot")
            self.assertEqual(self.pool.statistics("bot")["used"], 4)
            self.pool.prune("bot", reset=True)
            self.assertEqual(self.pool.statistics("bot")["remaining"], 4)

    async def test_thirty_is_an_estimate_and_official_limit_stops_new_targets(self):
        from genshin.errors import TooManyRequests

        await self.install(self.target, 100000001)
        remote = SimpleNamespace(request_game_record=AsyncMock())
        with patch("genshin.Client", return_value=remote):
            for i in range(100000010, 100000041):
                client = self.pool.client(self.guest, str(i))
            self.assertEqual(self.pool.statistics("bot")["used"], 31)
            self.assertEqual(self.pool.statistics("bot")["remaining"], 0)
            remote.request_game_record.side_effect = TooManyRequests({})
            with self.assertRaises(public_queries.PublicQuotaError):
                await client.request_game_record("index")
            with self.assertRaises(public_queries.PublicQuotaError):
                self.pool.client(self.guest, "100000041")
            remote.request_game_record.side_effect = None
            await self.pool.client(self.guest, "100000040").request_game_record("index")

    async def test_grant_revocation_and_invalid_remote_status(self):
        owner = self.target.owner
        self.vault.save(owner, "gs", "100000001", "cn", "ltuid=111; ltoken=synthetic")
        self.pool.settings(self.target, "使用全部ck")
        with self.assertRaises(ValueError):
            self.pool.client(self.guest, "100000010")
        self.pool.settings(self.target, "共享查询ck")
        remote = SimpleNamespace(request_game_record=AsyncMock())
        with patch("genshin.Client", return_value=remote):
            already_selected = self.pool.client(self.guest, "100000010")
            self.plugin.config.disable_private = True
            self.plugin.legacy_groups["bot"] = {"default": {"disable": ["配置"]}}
            revoke = self.event["message"] | {
                "raw_message": [{"type": "text", "data": "#取消共享查询CK"}],
            }
            self.assertEqual(
                await self.plugin.followup(**(self.event | {"message": revoke})),
                {"action": "abort"},
            )
            with self.assertRaisesRegex(ValueError, "授权已失效"):
                await already_selected.request_game_record("index")
            remote.request_game_record.assert_not_awaited()
            await self.drain()
            self.pool.settings(self.target, "共享查询ck")
            valid = self.pool.client(self.guest, "100000010")
            with self.assertRaisesRegex(ValueError, "本人授权"):
                await valid.request_game_record("dailyNote")
            remote.request_game_record.side_effect = InvalidCookies({})
            with self.assertRaisesRegex(ValueError, "授权已失效"):
                await valid.request_game_record("index")
            self.assertEqual(
                self.pool.statistics("bot")["entries"][0]["status"], "失效"
            )
            with self.assertRaises(ValueError):
                self.pool.client(self.guest, "100000010")

    async def test_inflight_public_result_is_discarded_when_grant_is_revoked(self):
        for grant in ("shared", "dedicated"):
            with self.subTest(grant=grant):
                if grant == "shared":
                    self.vault.save(
                        self.target.owner,
                        "gs",
                        "100000001",
                        "cn",
                        "ltuid=111; ltoken=fixture",
                    )
                    self.pool.settings(self.target, "使用用户ck")
                    self.pool.settings(self.target, "共享查询ck")
                    revoke = "取消共享查询ck"
                else:
                    await self.install(self.target, 100000002)
                    revoke = "删除公共查询ck"
                started = asyncio.Event()
                released = asyncio.Event()

                async def provider(path):
                    started.set()
                    await released.wait()
                    return {"role": {"nickname": "synthetic"}}

                request = AsyncMock(side_effect=provider)
                with patch(
                    "genshin.Client",
                    return_value=SimpleNamespace(request_game_record=request),
                ) as sdk:
                    client = self.pool.client(self.guest, "100000010")
                    pending = asyncio.create_task(client.request_game_record("index"))
                    try:
                        await asyncio.wait_for(started.wait(), timeout=1)
                        self.pool.settings(self.target, revoke)
                    finally:
                        released.set()
                    with self.assertRaisesRegex(ValueError, "授权已失效"):
                        await pending
                    request.assert_awaited_once_with("index")
                    sdk.assert_called_once()

    async def test_admin_stats_render_and_refresh_reset_have_distinct_counters(self):
        with patch("genshin.Client") as client:
            await self.plugin.admin_command(**self.event, text="#用户统计")
            await self.drain()
            self.assertIn("只有主人", self.plugin.deliver.await_args.args[1])
            client.assert_not_called()
        self.plugin.config.owners = ["111"]
        await self.install(self.target, 100000001)
        valid = SimpleNamespace(get_game_accounts=AsyncMock(return_value=[]))
        with patch("genshin.Client", return_value=valid):
            self.pool.client(self.guest, "100000010")
            for command in ("#用户统计", "#刷新用户统计"):
                await self.plugin.admin_command(**self.event, text=command)
                await self.drain()
            report = self.plugin.deliver.await_args_list[-2].args[1]
            self.assertEqual(report.values["data"]["publicPool"]["remaining"], 29)
            png = await asyncio.to_thread(render_miao, report)
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
            self.assertGreater(len(png), 10000)
            self.assertIn("缓存已刷新", self.plugin.deliver.await_args.args[1])
            self.assertEqual(self.pool.statistics("bot")["used"], 1)
            await self.plugin.admin_command(**self.event, text="#重置用户统计")
            await self.drain()
            self.assertIn("缓存已重置", self.plugin.deliver.await_args.args[1])
            self.assertEqual(self.pool.statistics("bot")["used"], 0)

    async def test_delete_invalid_rechecks_same_credential_status(self):
        uid = "100000001"
        other_uid = "100000002"
        owner = self.target.owner
        self.vault.save(owner, "gs", uid, "cn", "fixture=first")
        self.vault.save(owner, "gs", other_uid, "cn", "fixture=second")
        unavailable = SimpleNamespace(
            get_game_accounts=AsyncMock(side_effect=InvalidCookies({}))
        )
        with patch("genshin.Client", return_value=unavailable):
            for role in (uid, other_uid):
                self.assertEqual(await self.vault.check(owner, "gs", role), "失效")
        read = self.vault.admin_rows

        def refresh_after_snapshot(account):
            snapshot = read(account)
            with self.vault.store.connection(True) as db:
                db.execute(
                    "UPDATE account_state SET status='有效' WHERE owner=? AND game='gs' AND uid=?",
                    (owner, uid),
                )
            return snapshot

        self.plugin.config.owners = ["111"]
        with patch.object(self.vault, "admin_rows", side_effect=refresh_after_snapshot):
            await self.plugin.admin_command(**self.event, text="#删除失效用户")
            await self.drain()
        self.assertEqual(self.plugin.deliver.await_args.args[1], "已删除1个无效绑定")
        self.assertEqual(self.vault.uids(owner, "gs"), [uid])
