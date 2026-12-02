"""Exercise pinned note aliases, permission gates, and the background inbox."""

import asyncio
import re
import tempfile
import unittest
from pathlib import Path
from time import monotonic
from unittest.mock import ANY, AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths

from plugin import ACCOUNT_PATTERN, Target, create_plugin
from maibot_yunzai_services.game import note_command
from maibot_yunzai_services.chat_tools import Draft
from maibot_yunzai_services.media import MiaoView


class NoteAliasTests(unittest.IsolatedAsyncioTestCase):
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
        self.target = Target("qq", "12345", "54321", "99999", "test", "")

    def event(self, command: str) -> dict:
        return {
            "text": command,
            "platform": "qq",
            "group_id": self.target.group,
            "user_id": self.target.user,
            "stream_id": self.target.stream,
            "message": {
                "account_id": self.target.account,
                "raw_message": [{"type": "text", "data": command}],
            },
        }

    async def wait_for_jobs(self) -> None:
        await asyncio.gather(*self.plugin.inbox_tasks.values())

    @staticmethod
    def delivered_views() -> tuple[list, AsyncMock]:
        views = []

        async def deliver(target, result, source=""):
            async for item in result:
                views.append(item)

        return views, AsyncMock(side_effect=deliver)

    def test_fixed_note_aliases_and_nonmatches(self) -> None:
        for command, game in {
            "体力": "gs",
            "原神树脂": "gs",
            "##查询体力": "gs",
            "井原神树脂": "gs",
            "※查询体力": "sr",
            "#崩坏星穹铁道体力": "sr",
            "星轨树脂": "sr",
            "#铁道体力": "sr",
            "#绝区树脂": "zzz",
            "绝区零查询体力": "zzz",
            "％体力": "zzz",
            "%电量": "zzz",
        }.items():
            self.assertTrue(re.fullmatch(ACCOUNT_PATTERN, command), command)
            self.assertEqual(note_command(command)[0], game, command)
        for command in (
            "电量",
            "我的体力",
            "买体力",
            "#体力123456789",
            "绝区零体力推送",
        ):
            self.assertIsNone(note_command(command))
            self.assertIsNone(re.fullmatch(ACCOUNT_PATTERN, command))

    async def test_diaries_claim_once_before_fetch_and_keep_the_selected_game(self) -> None:
        store = self.plugin.game.store
        store.bind(self.target.owner, "gs", "100000001")
        store.bind(self.target.owner, "sr", "800000001")
        with (
            patch("maibot_yunzai_services.game.diary_report", new_callable=AsyncMock) as report,
            patch.object(self.plugin, "deliver", new_callable=AsyncMock) as deliver,
        ):
            report.return_value = "已读取札记"
            for text, game, cmd in (
                ("札记二月", "gs", "札记二月"),
                ("#原石", "gs", "原石"),
                ("##星琼统计", "sr", "星琼统计"),
                ("#去年星铁星琼统计", "sr", "去年星琼统计"),
                ("今年原石统计", "gs", "今年原石统计"),
            ):
                with self.subTest(text=text):
                    self.assertIsNotNone(re.fullmatch(ACCOUNT_PATTERN, text))
                    self.assertEqual(await self.plugin.followup(**self.event(text)), {"action": "abort"})
                    report.assert_not_awaited()
                    await self.wait_for_jobs()
                    uid = "800000001" if game == "sr" else "100000001"
                    report.assert_awaited_once_with(
                        self.plugin.game.vault, self.target.owner, self.target.account, game, uid, cmd,
                        backfill=ANY,
                    )
                    deliver.assert_awaited_once()
                    report.reset_mock()
                    deliver.reset_mock()
            for text in ("原石", "上个月攒了好多原石", "去年星铁星琼统计是真的吗"):
                self.assertIsNone(re.fullmatch(ACCOUNT_PATTERN, text))
                self.assertEqual(await self.plugin.followup(**self.event(text)), {"action": "continue"})
            self.plugin.legacy_groups[self.target.account] = {self.target.group: {"disable": ["札记查询"]}}
            self.assertEqual(await self.plugin.followup(**self.event("札记")), {"action": "continue"})
            report.assert_not_awaited()
            deliver.assert_not_awaited()

    async def test_zenless_card_requires_only_the_fields_used_on_the_original_card(self):
        uid = "100000001"
        vault = self.plugin.game.vault
        vault.save(self.target.owner, "zzz", uid, "cn", "test=fixture")
        self.plugin.game.store.bind(self.target.owner, "zzz", uid)
        client = vault.client(self.target.owner, "zzz", uid)
        payload = {
            "energy": {"progress": {"current": 237, "max": 240}, "restore": 900},
            "vitality": {"current": 200, "max": 400},
            "card_sign": "CardSignNo",
            "vhs_sale": {"sale_state": "SaleStateDoing"},
        }
        views, deliver = self.delivered_views()
        with (
            patch.object(vault, "client", return_value=client),
            patch.object(type(client), "_request_zzz_record", new_callable=AsyncMock, return_value=payload) as api,
            patch.object(self.plugin, "deliver", new=deliver),
        ):
            self.assertEqual(await self.plugin.followup(**self.event("%电量")), {"action": "abort"})
            api.assert_not_awaited()
            await self.wait_for_jobs()
            api.assert_awaited_once_with("note", int(uid), lang=None)
        self.assertEqual(len(views), 1)
        data = views[0].values["data"]
        self.assertEqual((data["energy"]["progress"]["current"], data["card"], data["sale_state"]),
                         (237, "未完成", "正在营业"))

    async def test_sdk_ack_before_fetch_and_genshin_credential_order(self) -> None:
        vault = self.plugin.game.vault
        uids = ["123456789", "123456788"]
        for uid in uids:
            vault.save(self.target.owner, "gs", uid, "cn", "fixture-cookie")
            self.plugin.game.store.bind(self.target.owner, "gs", uid)
        started = asyncio.Event()
        release = asyncio.Event()
        views, deliver = self.delivered_views()
        event = self.event("#树脂")
        event["message"]["raw_message"].append({"type": "image", "data": {}})

        async def note(vault, owner, game, uid):
            started.set()
            await release.wait()
            return MiaoView("note", {"game": game, "uid": uid, "data": {}})

        with (
            patch(
                "maibot_yunzai_services.game.note_view", new=AsyncMock(side_effect=note)
            ) as fetch,
            patch.object(self.plugin, "deliver", new=deliver),
        ):
            self.assertEqual(
                await self.plugin.account_command(**event),
                (True, None, 2),
            )
            fetch.assert_not_awaited()
            await asyncio.wait_for(started.wait(), timeout=2)
            self.assertEqual(views, [])
            release.set()
            await self.wait_for_jobs()
        self.assertEqual(
            [(c.args[1], c.args[2], c.args[3]) for c in fetch.await_args_list],
            [(self.target.owner, "gs", uid) for uid in uids],
        )
        self.assertEqual([view.mode for view in views], ["note", "note"])

    async def test_group_gate_and_active_zzz_account(self) -> None:
        store = self.plugin.game.store
        for uid in ("123456789", "123456788"):
            self.plugin.game.vault.save(
                self.target.owner, "zzz", uid, "cn", "fixture-cookie"
            )
            store.bind(self.target.owner, "zzz", uid)
        scopes = {"99999": {"enable": ["用户绑定"]}}
        self.plugin.legacy_groups[self.target.account] = scopes
        event = self.event("#绝区查询体力")
        event["message"]["raw_message"].append({"type": "reply", "data": {"target_message_id": "123"}})
        view = MiaoView("note", {"game": "zzz", "uid": "123456788", "data": {}})
        views, deliver = self.delivered_views()
        with (
            patch(
                "maibot_yunzai_services.game.note_view",
                new=AsyncMock(return_value=view),
            ) as fetch,
            patch.object(self.plugin, "deliver", new=deliver),
        ):
            self.assertEqual(
                await self.plugin.followup(**event), {"action": "continue"}
            )
            scopes["99999"] = {"disable": ["体力查询"]}
            self.assertEqual(
                await self.plugin.account_command(**event), (False, None, 0)
            )
            fetch.assert_not_awaited()
            scopes["99999"] = {"enable": ["体力查询"]}
            self.assertEqual(await self.plugin.followup(**event), {"action": "abort"})
            fetch.assert_not_awaited()
            await self.wait_for_jobs()
        fetch.assert_awaited_once_with(
            self.plugin.game.vault, self.target.owner, "zzz", "123456788"
        )
        self.assertEqual(views, [view])

    async def test_draft_and_noncommand_segments_keep_their_flow(self) -> None:
        target = self.target
        note = AsyncMock()
        with patch("maibot_yunzai_services.game.note_view", note):
            draft = Draft(target.group, "草稿", monotonic() + 60)
            self.plugin.chat_tools.drafts[target.conversation] = draft
            plain = self.event("体力")
            self.assertEqual(
                await self.plugin.account_command(**plain), (False, None, 0)
            )
            self.assertEqual(await self.plugin.followup(**plain), {"action": "abort"})
            self.assertEqual(draft.parts, [{"type": "text", "data": {"text": "体力"}}])
            self.plugin.chat_tools.drafts.pop(target.conversation)

            repeated = Draft(target.group, None, monotonic() + 60)
            self.plugin.chat_tools.drafts[target.conversation] = repeated
            self.plugin.config.owners = [target.user]
            with patch.object(
                self.plugin.chat_tools, "send_parts", new=AsyncMock()
            ) as send:
                self.assertEqual(
                    await self.plugin.followup(**plain), {"action": "abort"}
                )
            send.assert_awaited_once()

            for part in (
                {"type": "json", "data": {"data": "{}"}},
                {"type": "at", "data": {"target_user_id": "23456"}},
            ):
                mixed = self.event("#体力")
                mixed["message"]["raw_message"].append(part)
                self.assertEqual(
                    await self.plugin.account_command(**mixed), (False, None, 0)
                )
                self.assertEqual(
                    await self.plugin.followup(**mixed), {"action": "continue"}
                )
            notice = self.event("#体力")
            notice["message"]["is_notify"] = True
            self.assertEqual(
                await self.plugin.account_command(**notice), (False, None, 0)
            )
            self.assertEqual(
                await self.plugin.followup(**notice), {"action": "continue"}
            )
        note.assert_not_awaited()
