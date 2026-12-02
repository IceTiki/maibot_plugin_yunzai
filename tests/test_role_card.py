"""Verify the role card against the pinned genshin model and template."""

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
const engineImport = relative => import(pathToFileURL(path.join(engine, relative)).href)
globalThis.logger = {warn() {}, error() {}, info() {}}
for (const kind of ['character','material','weapon','artifact']) {
  await engineImport('runtime/resources/meta-gs/' + kind + '/index.js')
}
const {Character} = await engineImport('runtime/models/index.js')
const {RecordView} = await engineImport('record-view.mjs')
const elements = Object.fromEntries([...fs.readFileSync(path.join(input.reference, 'defSet/element/role.yaml'), 'utf8')
  .matchAll(/^([^#\s][^:]*):\s*([^\s#]+)$/gm)].map(([,name,value]) => [name, value]))
const load = new Function('base','MysInfo','gsCfg','lodash','moment','fs','Character',
  fs.readFileSync(path.join(input.reference,'model/roleIndex.js'),'utf8')
    .replace(/^import .+$/gm,'').replace('export default class','class') + '\nreturn RoleIndex')
const resources = 'html/player/role-card.html'
const render = root => template.compile(fs.readFileSync(path.join(root,resources),'utf8')
  .replace(/{{(?:extend|block) [^}]*}}|{{\/block}}/g,''))
const renderOriginal = render(path.join(input.reference,'resources'))
const renderCandidate = render(path.join(engine,'genshin-visuals'))
const res = {_res_path:'fixture:/genshin/',_miao_path:'fixture:/miao/'}
const stats = {active_day_number:96,achievement_number:215,avatar_number:9,way_point_number:90,
  precious_chest_number:50,luxurious_chest_number:15,exquisite_chest_number:67,
  common_chest_number:60,magic_chest_number:2,iceculus_number:81,moonoculus_number:195}
const places = [
  {id:99,name:'尚未收录的合成地区',exploration_percentage:452},
  {id:7,name:'旧官方名称',exploration_percentage:650},
  {id:1,name:'蒙德',exploration_percentage:1000},
  {id:20,name:'不同标签',exploration_percentage:210},
  {id:15,name:'纳塔',exploration_percentage:850},
  {id:19,name:'空之神殿',exploration_percentage:650}
]
const members = [
  [10000005,'旅行者',6], ['10000007','旅行者',5], [10000042,'刻晴',4], [10000046,'胡桃',0],
  [10000037,'甘雨',2], [10000054,'珊瑚宫心海',1], [10000047,'枫原万叶',0], [10000016,'迪卢克',0],
  [10000002,'神里绫华',0]
].map(([id,name,actived_constellation_num],index) => ({id,name,level:91-index,actived_constellation_num}))
const cases = [
  {uid:'100000001',sender:{card:'  测试卡 100000001 ',nickname:'隐藏昵称'},
    data:{role:{level:60},stats,world_explorations:places,avatars:members}},
  {uid:'100000002',sender:{nickname:'  测试昵称 100000002 100000002  '},
    data:{stats,world_explorations:[],avatars:[]}},
  {uid:'100000003',sender:{},data:{stats:{...stats,way_point_number:undefined},
    world_explorations:[],avatars:[{id:10000042,name:'刻晴'}]}}
]
const out = []
for (const fixture of cases) {
  const base = class { constructor(e) { this.e = e; this.screenData = {} } }
  const provider = {get:async (_event, endpoint) => {
    if (endpoint !== 'index') throw Error('Unexpected role card request')
    return {retcode:0,data:structuredClone(fixture.data)}
  }}
  const Original = load(base,provider,{getdefSet:(type) => type === 'element' ? elements : {}},
    lodash,moment,fs,Character)
  const event = {uid:fixture.uid,user_id:'12345',sender:fixture.sender}
  const left = await new Original(event).roleCard()
  const right = new RecordView({uid:fixture.uid,user:event.user_id,
    sender:fixture.sender.card || fixture.sender.nickname}).roleCardData(fixture.data)
  const summary = data => ({name:data.name,uid:data.uid,
    avatars:data.avatars.map(({name,element,img})=>({name,element,img})),
    line:data.line.map(row=>row.map(({lable,num})=>({lable,num})))})
  out.push({original:summary(left),candidate:summary(right),
    originalHtml:renderOriginal({...res,...left}), candidateHtml:renderCandidate({...res,...right})})
}
const localView = new RecordView({uid:'100000004'})
const empty = localView.roleCardData({})
const unknown = localView.roleCardData({avatars:[{id:99999999,name:'尚未收录角色'}, {id:10000042}]})
process.stdout.write(JSON.stringify({out,empty,unknown}), () => process.exit(0))
"""


@unittest.skipUnless(
    os.environ.get("GENSHIN_REFERENCE") and shutil.which("node"),
    "Set GENSHIN_REFERENCE to the pinned genshin checkout for reference replay",
)
class RoleCardTests(unittest.TestCase):
    def test_original_model_elements_artwork_and_template(self) -> None:
        completed = subprocess.run(
            ["node", "--input-type=module", "-e", SCRIPT],
            input=json.dumps(
                {"root": str(ROOT), "reference": os.environ["GENSHIN_REFERENCE"]}
            ),
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        for case, row in enumerate(result["out"], 1):
            with self.subTest(case=case):
                self.assertEqual(row["candidate"], row["original"])
                self.assertEqual(row["candidateHtml"], row["originalHtml"])
        first, second, third = result["out"]
        first_card = first["candidate"]
        self.assertEqual(first_card["name"], "测试卡")
        self.assertEqual(
            first_card["line"][2][0], {"lable": "尚未收...", "num": "45.2%"}
        )
        self.assertEqual(len(first_card["avatars"]), 8)
        travelers = first_card["avatars"][:2]
        self.assertEqual(
            [(v["name"], v["element"]) for v in travelers], [("空", "风"), ("荧", "风")]
        )
        self.assertNotEqual(travelers[0]["img"], travelers[1]["img"])
        self.assertIn("6命", first["candidateHtml"])
        self.assertNotIn("0命", first["candidateHtml"])
        self.assertEqual(second["candidate"]["name"], "测试昵称  100000002")
        self.assertNotIn('class="item-bg"', second["candidateHtml"])
        self.assertEqual(third["candidate"]["name"], "")
        self.assertEqual(result["empty"]["avatars"], [])
        self.assertEqual(
            result["unknown"]["avatars"][0]["img"], "/common/item/face.webp"
        )
        self.assertEqual(result["unknown"]["avatars"][1]["element"], "雷")
