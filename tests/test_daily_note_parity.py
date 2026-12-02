"""Replay sanitized daily notes against the pinned genshin card model."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from yunzai.notes import genshin_fields, rail_fields, zzz_fields


NOW = datetime(2026, 11, 27, 23, 50, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[1]
UID = "100000001"
GENSHIN = {
    "current_resin": 36,
    "max_resin": 200,
    "resin_recovery_time": "900",
    "current_home_coin": 120,
    "max_home_coin": 2400,
    "home_coin_recovery_time": "86400",
    "finished_task_num": 2,
    "total_task_num": 4,
    "is_extra_task_reward_received": False,
    "expeditions": [{"remained_time": "120"}],
    "current_expedition_num": 3,
    "max_expedition_num": 5,
    "remain_resin_discount_num": 2,
    "resin_discount_num_limit": 3,
    "transformer": {
        "obtained": True,
        "recovery_time": {
            "reached": True,
            "Day": 0,
            "Hour": 0,
            "Minute": 0,
            "Second": 1,
        },
    },
}
RAIL = {
    "current_stamina": 187,
    "max_stamina": 300,
    "accepted_epedition_num": 1,
    "total_expedition_num": 4,
    "expeditions": [
        {"name": "合成委托", "avatars": ["fixture-avatar"], "remaining_time": 0}
    ],
}
ZZZ_FULL = {
    "energy": {"progress": {"current": 240, "max": 240}, "restore": 0},
    "vitality": {"current": 400, "max": 400},
    "card_sign": "CardSignDone",
    "vhs_sale": {"sale_state": "SaleStateDoing"},
}
ZZZ_RESTORING = {
    "energy": {"progress": {"current": 237, "max": 240}, "restore": 900},
    "vitality": {"current": 200, "max": 400},
    "card_sign": "CardSignTodo",
    "vhs_sale": {"sale_state": "SaleStateNoOpen"},
}


def rail_note(seconds: int) -> SimpleNamespace:
    """Construct the SDK's normalized shape from the synthetic API response."""
    expedition = RAIL["expeditions"][0]
    return SimpleNamespace(
        current_stamina=RAIL["current_stamina"],
        max_stamina=RAIL["max_stamina"],
        accepted_expedition_num=RAIL["accepted_epedition_num"],
        total_expedition_num=RAIL["total_expedition_num"],
        expeditions=[
            SimpleNamespace(
                **{
                    **expedition,
                    "remaining_time": timedelta(seconds=expedition["remaining_time"]),
                }
            )
        ],
        stamina_recover_time=timedelta(seconds=seconds),
    )


class DailyNoteFieldsTests(unittest.TestCase):
    def test_zzz_battery_and_daily_status(self):
        full = zzz_fields(ZZZ_FULL, NOW)
        self.assertNotIn("resinMaxTime", full)
        self.assertEqual(full["card"], "已完成")
        self.assertEqual(full["sale_state"], "正在营业")
        restoring = zzz_fields(ZZZ_RESTORING, NOW)
        self.assertEqual(restoring["resinMaxTimeMb2Day"], "明天")
        self.assertEqual(restoring["resinMaxTimeMb2"], "凌晨12:05")
        self.assertEqual(restoring["card"], "未完成")
        self.assertEqual(restoring["sale_state"], "未营业")

    def test_genshin_preserves_official_expedition_count_and_transformer_status(self):
        fields = genshin_fields(GENSHIN, NOW)
        self.assertEqual(fields["resinMaxTime"], "明天 00:05")
        self.assertEqual(fields["coinTime"], "1天0小时0分钟")
        self.assertEqual(fields["current_expedition_num"], 3)
        self.assertEqual(fields["remainedTime"], " 23:52")
        self.assertTrue(fields["transformer"]["reached"])
        cooling = {
            **GENSHIN,
            "transformer": {
                "obtained": True,
                "recovery_time": {
                    "reached": False,
                    "Day": 0,
                    "Hour": 0,
                    "Minute": 0,
                    "Second": 0,
                },
            },
        }
        self.assertFalse(genshin_fields(cooling, NOW)["transformer"]["reached"])

    def test_rail_countdown_matches_pinned_clock_rules(self):
        for seconds, expected in (
            (0, ""),
            (900, "15分钟0秒"),
            (901, "15分钟1秒 | [明日]00:05"),
            (86400, "1天0小时0分钟0秒 | [今日]23:50"),
            (90001, "1天1小时0分钟1秒 | [明日]00:50"),
        ):
            with self.subTest(seconds=seconds):
                self.assertEqual(
                    rail_fields(rail_note(seconds), NOW)["resinMaxTime"], expected
                )


@unittest.skipUnless(
    os.environ.get("GENSHIN_REFERENCE") and shutil.which("node"),
    "Set GENSHIN_REFERENCE to the pinned genshin checkout for reference replay",
)
class DailyNoteReferenceTests(unittest.TestCase):
    def test_pinned_model_and_templates_match_visible_note_text(self):
        genshin_cases = [
            GENSHIN,
            {
                **GENSHIN,
                "resin_recovery_time": "0",
                "home_coin_recovery_time": "900",
                "expeditions": [{"remained_time": "0"}],
                "transformer": {
                    "obtained": True,
                    "recovery_time": {
                        "reached": False,
                        "Day": 1,
                        "Hour": 0,
                        "Minute": 4,
                        "Second": 0,
                    },
                },
            },
        ]
        cases = [
            ("gs", note, {**genshin_fields(note, NOW), "day": "11-27 23:50 星期五"})
            for note in genshin_cases
        ]
        for seconds in (0, 900, 901, 86400, 90001):
            fields = rail_fields(rail_note(seconds), NOW)
            fields.update(day="星期五", nowDay="2026年11月27日")
            cases.append(("sr", {**RAIL, "stamina_recover_time": seconds}, fields))
        for note in (ZZZ_FULL, ZZZ_RESTORING):
            fields = zzz_fields(note, NOW)
            fields["dayMb2"] = "2026年11月27日 23:50 星期五"
            cases.append(("zzz", note, fields))

        script = r"""
import fs from 'node:fs'
import path from 'node:path'
import {createRequire} from 'node:module'
const input = JSON.parse(fs.readFileSync(0, 'utf8'))
const engine = path.join(input.project, 'engine')
const require = createRequire(path.join(engine, 'package.json'))
const template = require(path.join(engine, 'vendor/art-template-4.13.2.cjs'))
const moment = require('moment')
const lodash = require('lodash')
const NativeDate = Date
globalThis.Date = class extends NativeDate {
  constructor(...args) { super(...(args.length ? args : [input.now])) }
  static now() { return NativeDate.parse(input.now) }
}
const readModel = name => fs.readFileSync(path.join(input.reference, 'model', name), 'utf8')
  .replace(/^import .+$/gm, '').replace('export default class', 'class')
const Base = class { constructor(e) { this.e = e } }
const Note = new Function('moment', 'lodash', 'base', 'Character', readModel('note.js') + '\nreturn Note')(
  moment, lodash, Base, {get: () => ({})}
)
const loadZzz = new Function('moment', 'lodash', 'base', 'MysInfo', readModel('noteZzz.js') + '\nreturn Note')
const clean = html => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()
const results = await Promise.all(input.cases.map(async ([game, response, local]) => {
  let original
  if (game === 'zzz') {
    const ZzzNote = loadZzz(moment, lodash, Base, {
      get: async (_event, type) => {
        if (type === 'getFp') return {data: {device_fp: 'fixture'}}
        if ('dailyNote' in type) return [{retcode: 0, data: response}]
        throw new Error('Unexpected note provider request')
      }
    })
    original = await ZzzNote.get({uid: input.uid, sender: {card: '测试'}})
  } else {
    const note = new Note({uid: input.uid})
    original = game === 'gs' ? note.noteData({data: response}) : note.noteSr({data: response})
  }
  const filename = game === 'zzz' ? 'ZZZero/html/dailyNote/note.html' : 'html/player/daily-note-' + game + '.html'
  const render = root => template.compile(
    fs.readFileSync(path.join(root, filename), 'utf8')
      .replace(/{{(?:extend|block) [^}]*}}|{{\/block}}/g, '')
  )
  const referenceRender = render(path.join(input.reference, 'resources'))
  const localRender = render(path.join(engine, 'genshin-visuals'))
  return [
    clean(referenceRender(original)),
    clean(localRender({uid: input.uid, ...local}))
  ]
}))
process.stdout.write(JSON.stringify(results))
"""
        completed = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            input=json.dumps(
                {
                    "cases": cases,
                    "now": NOW.isoformat(),
                    "project": str(ROOT),
                    "reference": os.environ["GENSHIN_REFERENCE"],
                    "uid": UID,
                }
            ),
            env={**os.environ, "TZ": "UTC"},
            capture_output=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        for case, (expected, actual) in zip(
            cases, json.loads(completed.stdout), strict=True
        ):
            with self.subTest(
                game=case[0], recovery=case[1].get("stamina_recover_time")
            ):
                self.assertEqual(actual, expected)
