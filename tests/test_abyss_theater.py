"""Cover activity timing, theater seasons and account record fallbacks offline."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths

import plugin as entry
import yunzai.chronicle as chronicle_module
from yunzai.media import MiaoView
from yunzai.transport import Target


ROOT = Path(__file__).resolve().parents[1]
UID = "100000001"
PRIMARY = "https://img.miyoushe.com/avatar-main.png"
FALLBACK = "https://img.miyoushe.com/avatar-backup.png"
BUFF = "https://img.miyoushe.com/buff.png"
CHOICE = "https://img.miyoushe.com/choice.png"


def season(rounds: int) -> dict:
    return {
        "has_data": True,
        "has_detail_data": True,
        "detail": {
            "rounds_data": [
                {"buffs": [{"icon": BUFF}], "choice_cards": [{"icon": CHOICE}]}
            ]
        },
        "stat": {"max_round_id": rounds},
    }


class ActivityReplyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.client = SimpleNamespace(
            default_game="gs",
            request_game_record=AsyncMock(
                return_value={
                    "role": {"game_head_icon": PRIMARY, "AvatarUrl": FALLBACK}
                }
            ),
            get_genshin_spiral_abyss=AsyncMock(),
            get_imaginarium_theater=AsyncMock(),
        )
        self.target = Target("qq", "bot", "player", "", "test", "")
        self.service = SimpleNamespace(
            vault=SimpleNamespace(client=lambda *_: self.client),
            public_queries=SimpleNamespace(client=lambda *_: self.client),
            store=SimpleNamespace(
                path=ROOT / "fixture.sqlite", bindings=lambda *_: [UID]
            ),
            required_uid=lambda *_: UID,
        )

    async def query(self, command: str):
        return await chronicle_module.chronicle(
            self.service, self.target, "gs", command
        )

    async def test_no_abyss_battles_ignores_residual_rank(self):
        for zero in (0, "0", "00"):
            self.client.get_genshin_spiral_abyss.return_value = {
                "total_battle_times": zero,
                "damage_rank": [{"avatar_id": 10000042, "value": 985}],
            }
            self.assertEqual(await self.query("深渊"), f"uid{UID}，暂无挑战数据。")
        self.client.get_genshin_spiral_abyss.return_value = {"total_battle_times": 1}
        self.assertEqual(
            await self.query("深渊"), f"uid{UID}，数据还没更新，请稍后再试"
        )

    async def test_theater_single_and_multiple_seasons(self):
        with patch.object(chronicle_module, "pictures", AsyncMock(return_value={})):
            self.client.get_imaginarium_theater.return_value = {"data": [season(10)]}
            current = await self.query("剧诗")
            self.assertEqual(current.values["data"]["stat"]["max_round_id"], 10)
            self.assertEqual(await self.query("上期剧诗"), "该期暂无挑战记录")
            self.client.get_imaginarium_theater.return_value = {
                "data": [season(10), season(8)],
                "has_detail_data": False,
            }
            self.assertEqual(
                await self.query("剧诗"),
                f"uid{UID}，幻想真境剧诗数据还没更新，请稍后再试",
            )
            previous = await self.query("上期剧诗")
            self.assertEqual(previous.values["data"]["stat"]["max_round_id"], 8)

    async def test_theater_pending_and_empty_reply_before_asset_requests(self):
        pending = f"uid{UID}，幻想真境剧诗数据还没更新，请稍后再试"
        with patch.object(chronicle_module, "pictures", AsyncMock()) as pictures:
            for flag in (False, "false"):
                for response in (
                    {"has_detail_data": flag, "data": [season(10)]},
                    {"data": [{**season(10), "has_detail_data": flag}]},
                ):
                    self.client.get_imaginarium_theater.return_value = response
                    self.assertEqual(await self.query("剧诗"), pending)
            self.client.get_imaginarium_theater.return_value = {
                "data": [{**season(10), "has_data": "false", "has_detail_data": False}]
            }
            self.assertEqual(await self.query("剧诗"), "该期暂无挑战记录")
            pictures.assert_not_awaited()
            self.client.request_game_record.assert_not_awaited()

    async def test_theater_tries_backup_headshot_and_preserves_cached_primary(self):
        self.client.get_imaginarium_theater.return_value = {"data": [season(10)]}
        with patch.object(
            chronicle_module,
            "pictures",
            AsyncMock(return_value={FALLBACK: "cached.png"}),
        ) as pictures:
            alternate = await self.query("剧诗")
            self.assertEqual(
                pictures.await_args.args[1], {PRIMARY, FALLBACK, BUFF, CHOICE}
            )
            self.assertNotIn("game_head_icon", alternate.values["data"]["role"])
            self.assertEqual(alternate.values["data"]["role"]["AvatarUrl"], FALLBACK)
            self.assertEqual(alternate.values["newsImages"], {FALLBACK: "cached.png"})
            pictures.return_value = {PRIMARY: "primary.png", FALLBACK: "cached.png"}
            primary = await self.query("剧诗")
            self.assertEqual(primary.values["data"]["role"]["game_head_icon"], PRIMARY)
            self.client.request_game_record.return_value = {
                "role": {"AvatarUrl": FALLBACK}
            }
            await self.query("剧诗")
            self.assertIn(FALLBACK, pictures.await_args.args[1])


@unittest.skipUnless(shutil.which("node"), "Node.js required")
class TheaterQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_registered_theater_commands_ack_before_reply(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        bot = entry.create_plugin()
        bot.set_plugin_config({"plugin": {"enabled": True, "config_version": "0.1.0"}})
        bot._set_context(PluginContext("tiki.yunzai", paths=PluginPaths(root, root)))
        await bot.on_load()
        self.addAsyncCleanup(bot.on_unload)

        def event(text: str) -> dict:
            return {
                "text": text,
                "platform": "qq",
                "group_id": "99999",
                "user_id": "54321",
                "stream_id": "fixture",
                "message": {
                    "account_id": "12345",
                    "raw_message": [{"type": "text", "data": text}],
                },
            }

        with (
            patch.object(entry, "chronicle", new_callable=AsyncMock) as fetch,
            patch.object(bot, "deliver", new_callable=AsyncMock) as deliver,
        ):
            self.assertEqual(
                await bot.followup(**event("今晚聊聊怎么组剧诗队伍")),
                {"action": "continue"},
            )
            self.assertEqual(
                await bot.chronicle_command(**event("#幻境")), (False, None, 0)
            )
            bot.legacy_groups["12345"] = {"99999": {"disable": ["角色查询"]}}
            self.assertEqual(
                await bot.chronicle_command(**event("#剧诗")), (False, None, 0)
            )
            fetch.assert_not_awaited()
            deliver.assert_not_awaited()
            bot.legacy_groups["12345"] = {}

            async def query(*_args, **_kwargs):
                started.set()
                await release.wait()
                return MiaoView("theaterCombat", {})

            fetch.side_effect = query
            for command in ("#剧诗", "#幻想真境剧诗", "#上期剧诗"):
                with self.subTest(command=command):
                    started, release = asyncio.Event(), asyncio.Event()
                    fetch.reset_mock()
                    deliver.reset_mock()
                    task = asyncio.create_task(bot.chronicle_command(**event(command)))
                    try:
                        await asyncio.wait_for(started.wait(), timeout=3)
                        self.assertTrue(task.done())
                        self.assertEqual(task.result(), (True, None, 2))
                        deliver.assert_not_awaited()
                    finally:
                        release.set()
                        await task
                        await asyncio.gather(*bot.inbox_tasks.values())
                    fetch.assert_awaited_once()
                    deliver.assert_awaited_once()


class AbyssFloorModelTests(unittest.TestCase):
    def test_mixed_number_and_string_ids_keep_constellation_badge(self):
        script = r"""
import {RecordView} from './engine/record-view.mjs'
const upper = {timestamp:1795717800,avatars:[{id:10000042}]}
const lower = {avatars:[{id:'10000046'},{id:10000037}]}
const floor = {levels:[{battles:[upper,lower]},{battles:[upper]}]}
const index = {avatars:[{id:'10000042',actived_constellation_num:4},{id:10000046,actived_constellation_num:2}]}
const {list} = new RecordView({}).abyssFloorData(floor,index)
const result = list.map(room=>room.battles.map(battle=>battle.avatars.map(avatar=>avatar.life)))
process.stdout.write(JSON.stringify(result),()=>process.exit(0))
"""
        completed = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=ROOT,
            capture_output=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout), [[[4], [2, 0]]])
