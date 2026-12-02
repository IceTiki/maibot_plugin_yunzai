"""Compare the dev25 exploration card to the fixed genshin implementation."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = r"""
import fs from 'node:fs'
import path from 'node:path'
import {createRequire} from 'node:module'
import {pathToFileURL} from 'node:url'

const input = JSON.parse(fs.readFileSync(0, 'utf8'))
const engine = path.join(input.root, 'engine')
const require = createRequire(path.join(engine, 'package.json'))
const lodash = require('lodash')
const moment = require('moment')
const template = require(path.join(engine, 'vendor/art-template-4.13.2.cjs'))
const NativeDate = Date
globalThis.Date = class extends NativeDate {
  constructor(...args) { super(...(args.length ? args : ['2026-11-27T12:30:00+08:00'])) }
  static now() { return NativeDate.parse('2026-11-27T12:30:00+08:00') }
}
const {RecordView} = await import(pathToFileURL(path.join(engine, 'record-view.mjs')).href)
const limits = Object.fromEntries([...fs.readFileSync(path.join(input.reference, 'defSet/role/index.yaml'), 'utf8')
  .matchAll(/^(\w+):\s*(\d+)$/gm)].map(([,name,value]) => [name, Number(value)]))
const config = {getdefSet:(_key, section) => section === 'index' ? limits : {}}
const Reference = new Function('base', 'MysInfo', 'gsCfg', 'lodash', 'moment', 'fs', 'Character',
  fs.readFileSync(path.join(input.reference, 'model/roleIndex.js'), 'utf8')
    .replace(/^import .+$/gm, '').replace('export default class', 'class') + '\nreturn RoleIndex')
const Base = class { constructor(e) { this.e = e; this.screenData = {pluResPath:'fixture:'} } }
const render = (root, filename) => template.compile(fs.readFileSync(path.join(root, filename), 'utf8')
  .replace(/{{(?:extend|block) [^}]*}}|{{\/block}}/g, ''))
const originalRender = render(path.join(input.reference, 'resources'), 'html/player/role-explore.html')
const candidateRender = render(path.join(engine, 'genshin-visuals'), 'html/player/role-explore.html')
const visible = markup => markup.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()
const stats = {active_day_number:120, spiral_abyss:'12-3', avatar_number:9, full_fetter_avatar_num:4,
  way_point_number:135, domain_number:33, achievement_number:560, iceculus_number:81, moonoculus_number:195,
  anemoculus_number:65, geoculus_number:128, electroculus_number:150, dendroculus_number:155,
  hydroculus_number:200, pyroculus_number:201, precious_chest_number:1000,
  luxurious_chest_number:300, exquisite_chest_number:3000, common_chest_number:1200, magic_chest_number:200}
const role = {nickname:'合成旅行者',level:60,region:'天空岛'}
const places = [
  {id:6,name:'官方地表名',exploration_percentage:800,offerings:[{name:'流明石触媒',level:5}]},
  {id:7,name:'官方地下名',exploration_percentage:650},
  {id:10,name:'沉玉谷',exploration_percentage:600,offerings:[{name:'祀珑典仪',level:8}]},
  {id:11,name:'来歆山',exploration_percentage:701},
  {id:12,name:'沉玉谷南陵',exploration_percentage:812},
  {id:13,name:'沉玉谷上谷',exploration_percentage:925},
  {id:19,name:'空之神殿',exploration_percentage:750,offerings:[{name:'摹忆中枢·合成',level:4}]},
  {id:1,name:'蒙德',exploration_percentage:1000,level:8},
  {id:99,name:'尚未收录的新地区',exploration_percentage:452}
]
const cases = [
  {uid:'100000001', index:{role, stats:{...stats,
    role_combat:{is_unlock:true,has_detail_data:true,max_round_id:10,tarot_finished_cnt:6},
    hard_challenge:{is_unlock:true,has_data:true,difficulty:5}}, world_explorations:places,
    homes:[{level:10,comfort_num:22100,comfort_level_name:'富丽堂皇',item_num:193,visit_num:12}]},
    tcg:{level:10,avatar_card_num_gained:34,avatar_card_num_total:45,action_card_num_gained:78,action_card_num_total:90}},
  {uid:'100000002', index:{role:{nickname:'第二位玩家',level:40,region:'世界树'}, stats:{...stats,
    magic_chest_number:0, common_chest_number:0, role_combat:{is_unlock:true,has_detail_data:true,max_round_id:4,tarot_finished_cnt:'0'},
    hard_challenge:{is_unlock:true,has_data:false}}, world_explorations:[]},
    tcg:{level:0}},
  {uid:'100000003', index:{role:{game_head_icon:'fixture:'}, stats:{...stats,common_chest_number:3500,
    role_combat:{is_unlock:false},hard_challenge:{is_unlock:false}}, world_explorations:places.slice(0,2)},
    tcg:{}},
]
const out=[]
for (const fixture of cases) {
  const provider = {get:async (_event, query) => {
    if (!('index' in query) || !('basicInfo' in query)) throw Error('Unexpected exploration request')
    return [{retcode:0,data:structuredClone(fixture.index)}, {retcode:0,data:fixture.tcg}]
  }}
  const Pinned = Reference(Base, provider, config, lodash, moment, fs, {})
  const old = await new Pinned({uid:fixture.uid, member:{getAvatarUrl:async () => 'fixture:avatar'}}).roleExplore()
  const local = new RecordView({uid:fixture.uid,avatarUrl:'fixture:avatar'})
    .roleExploreData([structuredClone(fixture.index),fixture.tcg])
  const normalize = data => ({line:data.line.map(row => row.map(cell =>
    ({lable:cell.lable,num:cell.num,extra:cell.extra == null ? null : String(cell.extra),color:cell.color}))),
    explor:data.explor, basicInfo:data.basicInfo, gamename:data.gamename, gamelevel:data.gamelevel, gamefwq:data.gamefwq})
  out.push({original:normalize(old), candidate:normalize(local),
    originalText:visible(originalRender(old)), candidateText:visible(candidateRender(local))})
}
process.stdout.write(JSON.stringify(out), () => process.exit(0))
"""


@unittest.skipUnless(
    os.environ.get("GENSHIN_REFERENCE") and shutil.which("node"),
    "Set GENSHIN_REFERENCE to the pinned genshin checkout for reference replay",
)
class RoleExploreParityTests(unittest.TestCase):
    def test_visible_numbers_and_optional_sections_match_original_model(self) -> None:
        completed = subprocess.run(
            ["node", "--input-type=module", "-e", SCRIPT],
            input=json.dumps(
                {
                    "root": str(ROOT),
                    "reference": os.environ["GENSHIN_REFERENCE"],
                }
            ),
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        results = json.loads(completed.stdout)
        self.maxDiff = None
        for case, result in enumerate(results, 1):
            with self.subTest(case=case):
                self.assertEqual(result["candidate"], result["original"])
                self.assertEqual(result["candidateText"], result["originalText"])
        first, second, third = [result["candidateText"] for result in results]
        for text in ("尚未收...： 45.2%", "81 冰神瞳", "七圣召唤", "家园等级"):
            self.assertIn(text, first)
        for text in ("七圣召唤", "家园等级", "圣牌0"):
            self.assertNotIn(text, second)
        self.assertIn("0 | Lv.0", third)
