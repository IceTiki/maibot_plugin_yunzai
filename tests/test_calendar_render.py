"""Compare calendar rules and render all three game calendars offline."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from yunzai.media import MiaoView, render_miao


ROOT = Path(__file__).resolve().parents[1]
ICON = "https://fixture.mihoyo.com/calendar icon.png"
MISSING_BANNER = "https://fixture.mihoyo.com/calendar-banner.png"
REPLAY = r"""
import {readFileSync} from 'node:fs'
import path from 'node:path'
import {pathToFileURL} from 'node:url'
import {createRequire} from 'node:module'

const input = JSON.parse(readFileSync(0, 'utf8'))
const engine = path.join(input.project, 'engine')
const imports = name => import(pathToFileURL(path.join(engine, name)).href)
const require = createRequire(path.join(engine, 'package.json'))
const moment = require('moment')
const lodash = require('lodash')
const NativeDate = Date
globalThis.Date = class extends NativeDate {
  constructor(...args) { super(...(args.length ? args : ['2026-11-27T12:30:00+08:00'])) }
  static now() { return NativeDate.parse('2026-11-27T12:30:00+08:00') }
}
globalThis.logger = {warn() {}, info() {}, error() {}}
for (const game of ['gs', 'sr']) {
  for (const type of ['character', 'material']) {
    await imports(`runtime/resources/meta-${game}/${type}/index.js`)
  }
}
const {Character, Material} = await imports('runtime/models/index.js')
const {Cfg} = await imports('runtime/components/index.js')
const types = {gs:'Calendar', sr:'CalendarSr', zzz:'CalendarZZZ'}
const title = {gs:'原神合成活动', sr:'星铁合成活动', zzz:'绝区零合成活动'}
const bannerTitle = {gs:'合成祈愿概率UP', sr:'「合成」活动跃迁', zzz:'合成调频公告'}
const details = {gs:'活动时间〓2026/11/25 10:00:00 ~ 2026/11/29 12:00:00〓',
  sr:'活动时间※2026/11/25 10:00:00 - 2026/11/29 12:00:00※',
  zzz:'活动时间：2026/11/25 10:00:00 ~ 2026/11/29 12:00:00'}

function fixture(game, kind) {
  const announcement = {ann_id:9001, title:title[game], subtitle:'',
    start_time:'2026-11-24 10:00:00', end_time:'2026-11-30 12:00:00',
    tag_icon:input.icon, banner:input.banner}
  const version = {ann_id:9002, title:'9.0版本更新说明', subtitle:'9.0版本更新说明',
    start_time:'2026-11-18 11:00:00', end_time:'2026-12-30 06:00:00'}
  const rows = ['active', 'corrected', 'invalidCorrection'].includes(kind) ? [announcement] : kind === 'banner'
    ? [{...announcement, title:bannerTitle[game]}] : []
  const list = game === 'sr' ? [{list:[version, ...rows]}, {list:[]}]
    : [{list:[version]}, {list:rows}]
  return {
    listData:{data:kind === 'sparse' ? {} : {list, pic_list:[{type_list:[{list:[]}, {list:[]}]}]}},
    detailData:{data:{list:kind === 'banner' ? [] : rows.map(
      row => ({...row, content:details[game]})), pic_list:[]}},
    extraTimes:kind === 'corrected' ? {9001:{start:'2026-11-26 09:00:00', end:'2026-11-30 15:00:00'}} :
      kind === 'invalidCorrection' ? {9001:{start:'2026-11-29 12:00:00', end:'2026-11-25 10:00:00'}} : undefined
  }
}

const template = require(path.join(engine, 'vendor/art-template-4.13.2.cjs'))
const fragment = filename => template.compile(readFileSync(filename, 'utf8')
  .replace(/{{(?:extend|block) [^}]*}}|{{\/block}}/g, ''))
const clean = html => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()
const serializable = value => JSON.parse(JSON.stringify(value,
  (_key, item) => typeof item === 'function' ? item() : item))
const results = []
for (const [game, name] of Object.entries(types)) {
  if (input.payloads && !input.payloads[game]) continue
  const {default: calendar} = await imports('calendar/' + name + '.mjs')
  const kinds = input.payloads ? ['captured'] : ['active', 'empty', 'sparse', 'banner']
  if (!input.payloads && game === 'gs') kinds.push('corrected', 'invalidCorrection')
  for (const kind of kinds) {
    const payload = input.payloads?.[game] || fixture(game, kind)
    const item = {game, kind, data:await calendar.get(structuredClone(payload))}
    if (input.reference && ['active', 'empty', 'captured', 'corrected'].includes(kind)) {
      const files = new Map()
      const fetch = async url => ({json:async () => structuredClone(
        url.includes('getAnnList') ? payload.listData :
          url.includes('getAnnContent') ? payload.detailData : {status:0, data:payload.extraTimes || {}}
      )})
      globalThis.redis = {get:key => files.get(key)}
      const Data = {setCacheJSON: (key, data) => files.set(key, JSON.stringify(data))}
      let renderData
      const Common = {render: (_name, data) => { renderData = data }}
      const load = (base, exportName, Calendar) => {
        const src = readFileSync(path.join(input.reference, 'apps/wiki', base + '.js'), 'utf8')
          .replace(/^import .+$/gm, '').replace('export default ' + exportName, '')
        return new Function('lodash', 'moment', 'fetch', 'Common', 'Data', 'Cfg',
          'Character', 'Material', 'Calendar', src + '\nreturn ' + exportName)(
            lodash, moment, fetch, Common, Data, Cfg, Character, Material, Calendar
          )
      }
      let original = load('Calendar', 'Cal')
      if (game !== 'gs') original = load(name, 'Cal' + (game === 'sr' ? 'Sr' : 'ZZZ'), original)
      await original.render({msg:'#日历'})
      item.timelineMode = renderData.displayMode
      await original.render({msg:'#日历列表'})
      item.original = serializable(renderData)
      item.originalType = typeof renderData.abyss[0]?.type
      const originalTemplate = fragment(path.join(input.reference, 'resources/wiki/calendar.html'))
      const localTemplate = fragment(path.join(engine, 'templates/wiki/calendar.html'))
      item.originalText = clean(originalTemplate(item.original))
      item.localText = clean(localTemplate(item.data))
      item.abyssIcons = [...localTemplate(item.data).matchAll(/imgs\/([^"]+-icon\.png)/g)]
        .map(match => match[1])
    }
    results.push(item)
  }
}
process.stdout.write(JSON.stringify(results), () => process.exit(0))
"""


def replay(reference: str = "", payloads: dict | None = None) -> list[dict]:
    """Freeze Beijing time, then exercise the calendar rule input format."""
    completed = subprocess.run(
        ["node", "--input-type=module", "-e", REPLAY],
        input=json.dumps(
            {
                "project": str(ROOT),
                "reference": reference,
                "payloads": payloads,
                "icon": ICON,
                "banner": MISSING_BANNER,
            }
        ),
        env={**os.environ, "TZ": "Asia/Shanghai"},
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    )
    if completed.returncode != 0:
        raise AssertionError(completed.stderr)
    return json.loads(completed.stdout)


@unittest.skipUnless(shutil.which("node"), "Node.js required")
class CalendarRenderTests(unittest.TestCase):
    def test_timeline_and_list_render_with_and_without_announcements(self) -> None:
        with TemporaryDirectory() as directory:
            icon = Path(directory) / "fixture.png"
            Image.new("RGB", (24, 24), (5, 240, 159)).save(icon)
            for fixture in replay():
                game, kind, data = (fixture[key] for key in ("game", "kind", "data"))
                events = [event for row in data["list"] for event in row]
                if kind in {"corrected", "invalidCorrection"}:
                    expected = (
                        ("11-26 09:00", "11-30 15:00")
                        if kind == "corrected"
                        else ("11-25 10:00", "11-29 12:00")
                    )
                    self.assertEqual(
                        [(event["start"], event["end"]) for event in events], [expected]
                    )
                    continue
                if kind == "banner":
                    with self.subTest(game=game, kind=kind):
                        self.assertEqual(len(events), 1)
                        self.assertEqual(events[0]["type"], "character")
                        self.assertEqual(events[0]["banner"], MISSING_BANNER)
                    continue
                if kind == "active":
                    event = next(row for row in events if row["id"] == 9001)
                    self.assertEqual(event["start"], "11-25 10:00")
                    self.assertEqual(event["end"], "11-29 12:00")
                else:
                    self.assertEqual(events, [])
                self.assertEqual(data["nowTime"], "2026-11-27 12:30")
                self.assertTrue(data["abyss"] or kind == "sparse")
                if kind == "sparse":
                    continue
                images_by_mode = {}
                for mode in ("calendar", "list"):
                    with self.subTest(game=game, kind=kind, mode=mode):
                        image = render_miao(
                            MiaoView(
                                "calendar",
                                {
                                    "game": game,
                                    "data": {**data, "displayMode": mode},
                                    "calendarImages": (
                                        {ICON: str(icon)} if mode == "calendar" else {}
                                    ),
                                },
                            )
                        )
                        images_by_mode[mode] = image
                        with Image.open(io.BytesIO(image)) as screenshot:
                            self.assertEqual(screenshot.format, "PNG")
                            self.assertGreater(screenshot.width, 300)
                            self.assertGreater(screenshot.height, 100)
                            if kind == "active" and mode == "calendar":
                                self.assertIn(
                                    (5, 240, 159), screenshot.convert("RGB").getdata()
                                )
                self.assertNotEqual(
                    images_by_mode.get("calendar"), images_by_mode.get("list")
                )

    @unittest.skipUnless(os.environ.get("MIAO_REFERENCE"), "MIAO_REFERENCE is unset")
    def test_pinned_rule_outputs_and_visible_template_text(self) -> None:
        for fixture in replay(os.environ["MIAO_REFERENCE"]):
            game, kind = fixture["game"], fixture["kind"]
            if kind not in {"active", "empty", "corrected"}:
                continue
            with self.subTest(game=game, kind=kind):
                self.assertEqual(fixture["timelineMode"], "calendar")
                self.assertEqual(fixture["original"].pop("displayMode"), "list")
                self.assertEqual(fixture["data"], fixture["original"])
                self.assertEqual(fixture["localText"], fixture["originalText"])
                if game == "sr":
                    self.assertEqual(fixture["originalType"], "function")
                    self.assertIn("abyss-1-icon.png", fixture["abyssIcons"])
