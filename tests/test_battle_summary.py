"""Replay the pinned Genshin summary entries without MiYouShe requests."""

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths

import plugin
from yunzai import battle_summary, chronicle
from yunzai.media import MiaoView, ROOT
from yunzai.store import Store
from yunzai.transport import Target

UID = "100000001"
KEQING = "10000042"
HUTAO = "10000046"


class BattleSummaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "battle.sqlite3")
        self.avatar = json.loads(
            (ROOT / "tests/fixtures/keqing.json").read_text("utf-8")
        )
        self.target = Target("qq", "bot", "author", "", "", "")
        self.normalized = {
            KEQING: {
                "id": int(KEQING),
                "level": 95,
                "cons": 6,
                "artis": {},
                "_source": "mysPanel",
            },
            HUTAO: {"id": int(HUTAO), "level": 60},
        }
        theater = {"has_data": False, "has_detail_data": True}
        self.client = SimpleNamespace(
            default_game="gs",
            get_genshin_detailed_characters=AsyncMock(return_value={"list": [{}] * 4}),
            get_imaginarium_theater=AsyncMock(
                return_value={"data": [dict(theater), dict(theater)]}
            ),
            get_genshin_spiral_abyss=AsyncMock(
                return_value={
                    "floors": [{"levels": [{"battles": []}]}],
                }
            ),
            get_stygian_onslaught=AsyncMock(return_value=[]),
            request_game_record=AsyncMock(),
        )
        self.service = SimpleNamespace(
            store=self.store,
            required_uid=lambda *_: UID,
            vault=SimpleNamespace(client=lambda *_: self.client),
            public_queries=SimpleNamespace(client=lambda *_: self.client),
            calc=AsyncMock(return_value=self.normalized),
        )
        patch_picture = patch.object(
            battle_summary, "pictures", new=AsyncMock(return_value={})
        )
        patch_picture.start()
        self.addCleanup(patch_picture.stop)

    async def test_summary_refreshes_base_without_replacing_existing_showcase(self):
        old = {**self.avatar, "level": 90, "cons": 2}
        self.store.save_avatars("gs", UID, {KEQING: old})
        result = await chronicle.chronicle(
            self.service,
            self.target,
            "gs",
            "喵喵上期幻境",
            summary_raw="#喵喵上期幻境",
        )
        self.assertEqual(result.mode, "miaoTheater")
        self.assertEqual(
            result.values["avatars"][KEQING]["talent"], self.avatar["talent"]
        )
        self.assertEqual(
            result.values["avatars"][KEQING]["artis"], self.avatar["artis"]
        )
        stored = self.store.avatars("gs", UID)
        self.assertEqual(stored[KEQING], {**old, "level": 95, "cons": 6})
        self.assertEqual(stored[HUTAO]["level"], 60)
        self.client.get_imaginarium_theater.assert_awaited_once_with(
            int(UID),
            need_detail=True,
            raw=True,
        )

    async def test_fixed_abyss_empty_room_and_small_roster(self):
        self.client.get_genshin_detailed_characters.return_value = {"list": [{}] * 3}
        self.assertEqual(
            await battle_summary.report(self.service, self.target, "喵喵深渊"),
            "角色信息获取失败",
        )
        self.client.get_genshin_spiral_abyss.assert_awaited_once_with(
            int(UID),
            previous=False,
            raw=True,
        )
        self.service.calc.assert_not_awaited()
        self.assertEqual(self.store.avatars("gs", UID), {})

    async def test_current_detail_uses_live_equipment_without_erasing_cached_layer(
        self,
    ):
        old = {**self.avatar, "level": 90, "cons": 2}
        self.store.save_avatars("gs", UID, {KEQING: old})
        fresh = self.normalized[KEQING]
        fresh["weapon"] = {"name": "西风剑", "level": 80, "affix": 1, "promote": 5}
        fresh["artis"] = {"1": old["artis"]["2"]}
        fresh["talent"] = {"e": 8}
        result = await chronicle.chronicle(
            self.service,
            self.target,
            "gs",
            "幽境组队 100000002",
            use_summary=True,
        )
        self.assertEqual(result, "暂未获得本期幽境危战挑战数据...")
        self.client.get_stygian_onslaught.assert_awaited_once_with(int(UID), raw=True)
        result = await chronicle.chronicle(self.service, self.target, "gs", "喵喵剧诗")
        shown = result.values["avatars"][KEQING]
        self.assertEqual(shown["weapon"], fresh["weapon"])
        self.assertEqual(shown["artis"], fresh["artis"])
        self.assertEqual(shown["talent"], {**old["talent"], "e": 8})
        stored = self.store.avatars("gs", UID)[KEQING]
        self.assertEqual(stored["weapon"], old["weapon"])
        self.assertEqual(stored["artis"], old["artis"])
        self.assertEqual(stored["mysArtis"], fresh["artis"])
        self.assertEqual(stored["talent"], old["talent"])
        self.assertEqual(stored["_source"], old["_source"])

    async def test_public_abyss_never_attempts_private_detail(self):
        def no_own_cookie(*args):
            raise ValueError("fixture")

        self.service.vault.client = no_own_cookie
        empty = await battle_summary.report(self.service, self.target, "喵喵深渊")
        self.assertEqual(empty, "请绑定ck后再使用#喵喵深渊")
        self.client.get_genshin_spiral_abyss.return_value["floors"][0]["levels"][0][
            "battles"
        ] = [
            {"avatars": [{"id": int(KEQING)}]},
        ]
        self.client.request_game_record.return_value = {
            "list": [
                {"id": cid} for cid in (int(KEQING), int(HUTAO), 10000003, 10000007)
            ],
        }
        result = await battle_summary.report(self.service, self.target, "喵喵深渊")
        self.assertEqual(result.mode, "miaoAbyss")
        self.client.get_genshin_detailed_characters.assert_not_awaited()
        self.assertEqual(
            self.client.request_game_record.await_args.args, ("character/list",)
        )
        self.assertEqual(self.store.avatars("gs", UID), {})

    async def test_one_summary_switch_does_not_force_another(self):
        for raw, game, cmd, enabled, expected in (
            ("#喵喵危战单挑", "gs", "喵喵危战单挑", False, True),
            ("#喵喵剧诗 100000001", "gs", "喵喵剧诗 100000001", False, False),
            ("##喵喵幽境", "gs", "喵喵幽境", False, False),
            ("##本期深境 |12数据", "gs", "本期深境 |12数据", True, True),
            ("#上期深渊", "gs", "上期深渊", True, False),
            ("#上传剧诗", "gs", "上传剧诗", True, False),
            ("#喵喵危战", "sr", "喵喵危战", True, False),
        ):
            with self.subTest(command=raw):
                self.assertEqual(
                    battle_summary.enabled(game, cmd, raw, enabled), expected
                )

    async def test_disabled_ordinary_query_cannot_run_as_summary_fallback(self):
        with patch.object(battle_summary, "report", new=AsyncMock(return_value=None)):
            result = await chronicle.chronicle(
                self.service, self.target, "gs", "剧诗", use_summary=True,
                summary_fallback=False,
            )
        self.assertIsNone(result)
        self.client.get_imaginarium_theater.assert_not_awaited()

    async def test_sdk_takes_all_three_valid_summaries_before_io(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        bot = plugin.create_plugin()
        bot.set_plugin_config({"plugin": {"enabled": True, "config_version": "0.1.0"}})
        bot._set_context(
            PluginContext("tiki.yunzai", paths=PluginPaths(directory, directory))
        )
        await bot.on_load()
        self.addAsyncCleanup(bot.on_unload)

        def event(text):
            return {
                "text": text,
                "platform": "qq",
                "group_id": "99001",
                "user_id": "99002",
                "stream_id": "fixture",
                "message": {
                    "account_id": "99003",
                    "raw_message": [{"type": "text", "data": text}],
                },
            }

        with patch.object(plugin, "chronicle", new=AsyncMock()) as report:
            self.assertEqual(
                await bot.chronicle_command(**event("#喵喵剧诗 100000001")),
                (False, None, 0),
            )
            report.assert_not_awaited()
            for command in ("#上传深渊", "#喵喵剧诗", "#喵喵幽境单挑"):
                started, release = asyncio.Event(), asyncio.Event()

                async def held(*args, **kwargs):
                    started.set()
                    await release.wait()
                    return None

                report.side_effect = held
                try:
                    self.assertEqual(
                        await asyncio.wait_for(
                            bot.chronicle_command(**event(command)), 2
                        ),
                        (True, None, 2),
                    )
                    await asyncio.wait_for(started.wait(), 2)
                finally:
                    release.set()
                    await asyncio.gather(*bot.inbox_tasks.values())


@unittest.skipUnless(shutil.which("node"), "Bundled battle models require Node")
class BattleSummaryModelTests(unittest.TestCase):
    def test_trial_support_and_repeated_coop_keep_gear_separate(self):
        script = """
import fs from 'node:fs'
import {pathToFileURL} from 'node:url'
import path from 'node:path'
for (const kind of ['character', 'weapon', 'artifact']) {
  await import('./engine/runtime/resources/meta-gs/' + kind + '/index.js')
}
const source = fs.readFileSync(process.env.BATTLE_SUMMARY_MODULE, 'utf8')
  .replace('./runtime/models/index.js', pathToFileURL(path.resolve('engine/runtime/models/index.js')).href)
const {battleSummary} = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'))
const keqing = JSON.parse(fs.readFileSync('tests/fixtures/keqing.json', 'utf8'))
const own = {avatar_id: 10000042, name: '刻晴', level: 90, rank: 0}
const foreign = {...own, level: 100}
const guest = {avatar_id: 10000046, name: '胡桃', level: 90, rank: 6}
const now = 1795717800
const round = {
  round_id: 1, finish_time: now, splendour_buff: {summary: {total_level: 0}, buffs: []},
  avatars: [1, 2, 3].map(avatar_type => ({...own, avatar_type})),
}
const base = {uid: '100000001', avatars: {'10000042': keqing}, popularity: [{avatar_id: 10000046}]}
const theater = battleSummary({...base, mode:'miaoTheater', record:{
  schedule: {start_date_time: {month: 11}}, stat: {},
  detail: {rounds_data: [round], fight_statisic: {total_use_time: 100}},
}})
const fight = teams => ({
  name: '合成', second: 60, monster: {desc: []}, teams, best_avatar: [{avatar_id: 10000042, dps: 1000}],
})
const hard = battleSummary({...base, mode:'miaoHard', record:{
  schedule: {start_time: now, end_time: now + 86400},
  best: {best:{difficulty: 5, second: 60}, challenge: [fight([own, guest]), fight([foreign, guest])]},
}})
function cards (data) {
  return Object.fromEntries(Object.entries(data.avatars).map(([key, card]) => [
    key, [card.cons, card.weapon?.name || '', !!card.equipmentUnknown, !!card.is_popularity],
  ]))
}
const result = {theater: cards(theater), hard: cards(hard), rounds: hard.hard.challs.map(c => c.avatars.map(m => m.card_key))}
process.stdout.write(JSON.stringify(result), () => process.exit(0))
"""
        result = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=ROOT,
            env={
                **os.environ,
                "BATTLE_SUMMARY_MODULE": os.getenv(
                    "BATTLE_SUMMARY_MODULE", str(ROOT / "engine/battle-summary.mjs")
                ),
            },
            capture_output=True,
            check=True,
            encoding="utf-8",
            timeout=15,
        )
        data = json.loads(result.stdout)
        self.assertEqual(data["theater"][KEQING][1], "雾切之回光")
        self.assertEqual(data["theater"]["2:" + KEQING][:3], ["试用", "", True])
        self.assertEqual(data["theater"]["3:" + KEQING][:3], ["助演", "", True])
        self.assertEqual(data["hard"]["0:" + KEQING][1], "雾切之回光")
        self.assertEqual(data["hard"]["1:" + KEQING][1:3], ["", True])
        for index in (0, 1):
            self.assertEqual(data["hard"][f"{index}:{HUTAO}"], [6, "", True, True])
