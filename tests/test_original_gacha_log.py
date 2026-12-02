"""Offline regressions for the original Genshin record and statistics views."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from migrate import migrate
from yunzai.game import Game, HISTORY_PATTERN, uses_genshin_count
from yunzai.media import ROOT
from yunzai.store import Store
from yunzai.transport import Target

UID = "100000001"
RECENT = "100000002"
THIRD = "100000003"


class OriginalGachaLogEntryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "wishes.sqlite")
        self.game = Game(self.store)
        self.target = Target("qq", "bot", "qq-user", "", "", "")

    def import_wish(self, uid, record_id, *, game="gs", target=None):
        pool = "301" if game == "gs" else "11"
        row = {
            "id": record_id,
            "gacha_type": pool,
            "uigf_gacha_type": pool,
            "name": "嘉明" if game == "gs" else "三月七",
            "time": "2025-03-26 08:00:00",
            "item_type": "角色",
            "rank_type": "4",
        }
        data = {
            "info": {"version": "v4.0"},
            {"gs": "hk4e", "sr": "hkrpg"}[game]: [
                {"uid": uid, "list": [row]},
            ],
        }
        self.store.import_records(
            (target or self.target).owner, game, json.dumps(data).encode()
        )

    def history(self, cmd="角色记录", *, game="gs", uid="", miao=False):
        def calc(operation, **kwargs):
            if operation == "items":
                return {}
            return kwargs

        with patch("yunzai.game.calculate", side_effect=calc):
            return self.game.history(self.target, game, cmd, miao, imported_uid=uid)

    def test_fallback_uses_own_character_history_without_changing_binding(self):
        self.import_wish(UID, "2025032608000000001")
        self.import_wish(RECENT, "2025032608000000002")
        self.import_wish(
            THIRD, "2025032608000000003", target=replace(self.target, account="other")
        )
        self.import_wish(
            THIRD, "2025032608000000004", target=replace(self.target, user="else")
        )
        self.assertEqual(self.history().values["uid"], UID)
        self.store.bind(self.target.owner, "gs", THIRD)
        self.assertEqual(self.history().values["uid"], RECENT)
        self.assertEqual(self.history("角色统计").values["uid"], RECENT)
        self.assertEqual(self.store.bindings(self.target.owner, "gs")[0], THIRD)
        self.assertEqual(self.history(uid=UID).values["uid"], UID)
        self.assertEqual(
            self.history(uid=THIRD), "暂无抽卡记录\n#记录帮助，查看配置说明"
        )

    def test_no_binding_and_no_records_reply_with_game_specific_help(self):
        self.assertEqual(
            self.history(game="sr"), "暂无抽卡记录\n*记录帮助，查看配置说明"
        )
        self.assertEqual(self.history("角色统计"), "当前绑定uid暂无抽卡记录")

    def test_snapshot_mtime_beats_enum_order_backfills_and_does_not_change_on_retry(
        self,
    ):
        root = self.store.path.parent / "legacy"
        account = "90001"
        self.target = replace(self.target, account=account, user="90002")

        def legacy(uid, qq, stamp, record_id):
            path = root / "gachaJson" / qq / uid / "301.json"
            path.parent.mkdir(parents=True)
            path.write_text(
                json.dumps(
                    [
                        {
                            "id": record_id,
                            "gacha_type": "301",
                            "name": "嘉明",
                            "time": "2025-03-26 08:00:00",
                            "item_type": "角色",
                            "rank_type": "4",
                        }
                    ]
                ),
                encoding="utf-8",
            )
            os.utime(path, (stamp, stamp))
            return path

        legacy(UID, self.target.user, 1_741_000_002, "2025032608000000001")
        old = legacy(RECENT, self.target.user, 1_741_000_001, "2025032608000000002")
        legacy(THIRD, "90003", 1_741_000_003, "2025032608000000003")
        self.assertEqual(migrate(root, account, self.store)["抽卡新增"], 3)
        self.store.bind(self.target.owner, "gs", THIRD)
        self.assertEqual(self.history().values["uid"], UID)
        with self.store.connection(True) as db:
            db.execute("DELETE FROM character_log_times")
        self.assertEqual(self.history().values["uid"], RECENT)
        self.assertEqual(migrate(root, account, self.store)["抽卡新增"], 0)
        self.assertEqual(self.history().values["uid"], UID)
        os.utime(old, (1_741_000_004, 1_741_000_004))
        self.assertEqual(migrate(root, account, self.store)["抽卡新增"], 0)
        self.assertEqual(self.history().values["uid"], UID)
        self.import_wish(RECENT, "2025032608000000004")
        self.assertEqual(self.history().values["uid"], RECENT)
        self.import_wish(UID, "2025032608000000001")
        self.assertEqual(self.history().values["uid"], RECENT)

    def test_original_count_keeps_its_aliases_when_miao_open_and_sr_collab_routes(self):
        self.import_wish(UID, "2025032608000000001", game="sr")
        self.assertEqual(
            self.history("角色联动池池统计", game="sr", miao=True).values["data"][
                "pool"
            ],
            21,
        )
        self.assertEqual(
            self.history("集录记录", game="sr").values["data"]["pool"], 500
        )
        self.assertEqual(
            self.history("武器联动记录", game="sr").values["data"]["pool"], 22
        )
        self.assertTrue(re.fullmatch(HISTORY_PATTERN, "#星铁角色池池统计"))
        self.assertTrue(uses_genshin_count("新手统计", miao_stat=True))
        self.assertFalse(uses_genshin_count("角色池统计", miao_stat=True))


@unittest.skipUnless(shutil.which("node"), "Bundled gacha models require Node")
class OriginalGachaModelsTests(unittest.TestCase):
    def test_zero_pull_view_and_open_collab_counts(self):
        script = r"""
import fs from 'node:fs'
import path from 'node:path'
import {pathToFileURL} from 'node:url'
for (const game of ['gs','sr']) {
  for (const kind of ['character','weapon','artifact']) {
    await import(`./engine/runtime/resources/meta-${game}/${kind}/index.js`)
  }
}
async function model(name) {
  const file = path.join(process.env.GACHA_RECORD_MODEL_DIR, name + '.mjs')
  const source = fs.readFileSync(file,'utf8')
    .replaceAll(/['"]((?:\.\/|\.\.\/)[^'"]+)['"]/g, (_, relative) =>
      JSON.stringify(pathToFileURL(path.resolve('engine/gacha', relative)).href))
    .replace("'moment'", JSON.stringify(pathToFileURL(path.resolve('engine/node_modules/moment/moment.js')).href))
    .replace("'lodash'", JSON.stringify(pathToFileURL(path.resolve('engine/node_modules/lodash/lodash.js')).href))
  return import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'))
}
const {RecordLog} = await model('record-log')
const {RecordCount} = await model('record-count')
const uid = '100000001'
const row = (pool,name,item,time) => ({uigf_gacha_type:String(pool),name,item_type:item,time,rank_type:'5'})
const data = [
  row(11,'三月七','角色','2025-04-30 12:00:00'),
  row(21,'Archer','角色','2025-07-11 12:00:00'),
  row(22,'无可取代的东西','光锥','2025-07-11 12:00:02'),
  row(500,'三月七','角色','2025-07-11 12:00:03'),
]
const common = {uid,game:'sr',records:data}
const log = new RecordLog(common)
const result = {
  empty: log.getPool(2,'新手'),
  all: log.getAll().data.map(x=>[x.type,x.typeName,x.allNum,x.max]),
  collab: new RecordCount({...common,pool:21,poolName:'角色联动'}).analyseHistory(),
}
process.stdout.write(JSON.stringify(result), () => process.exit(0))
"""
        output = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=ROOT,
            env={
                **os.environ,
                "GACHA_RECORD_MODEL_DIR": os.getenv(
                    "GACHA_RECORD_MODEL_DIR",
                    str(ROOT / "engine/gacha"),
                ),
            },
            capture_output=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(output.returncode, 0, output.stderr)
        result = json.loads(output.stdout)
        self.assertEqual(result["empty"]["allNum"], 0)
        self.assertEqual(result["empty"]["firstTime"], "暂无")
        self.assertEqual(
            result["all"],
            [
                [11, "角色", 1, 90],
                [21, "角色联动", 1, 90],
                [22, "光锥联动", 1, 80],
                [500, "集录", 1, 90],
            ],
        )
        self.assertEqual(result["collab"]["pool"][0]["end"], "进行中")
        self.assertEqual(result["collab"]["pool"][0]["count"], 1)
