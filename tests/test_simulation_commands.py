"""Offline comparison of the native draw and weapon-path commands."""

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import random
import re
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from yunzai import simulation
from yunzai.store import Store
from yunzai.transport import Target


class SimulationCommandsTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "state.sqlite")
        self.target = Target("qq", "90001", "12345", "81001", "", "")
        clock = patch.object(simulation, "datetime", wraps=datetime)
        self.addCleanup(clock.stop)
        clock.start().now.return_value = datetime(2026, 1, 9, tzinfo=simulation.CN)
        self.featured = simulation.DATA["pools"][0]
        saved_random = random.getstate()
        self.addCleanup(random.setstate, saved_random)
        random.seed(20261127)

    def get(self, cmd: str, **kwargs):
        return simulation.simulate(self.store, self.target, cmd, False, 1, **kwargs)

    def read(self) -> dict:
        with self.store.connection() as db:
            return json.loads(
                db.execute(
                    "SELECT data FROM simulations WHERE owner=? AND chat=?",
                    (self.target.owner, self.target.group),
                ).fetchone()[0]
            )

    def test_weapon_path_first_second_clear_and_back_to_first(self) -> None:
        first, second = self.featured["weapon5"]
        self.assertEqual(self.get("定轨1"), f"定轨成功\n[  ] {first}\n[√] {second}")
        state = self.read()
        self.assertEqual(state["weapon"]["path"], 1)
        state["weapon"]["fate"] = 2
        with self.store.connection(True) as db:
            db.execute(
                "UPDATE simulations SET data=? WHERE owner=? AND chat=?",
                (json.dumps(state), self.target.owner, self.target.group),
            )
        self.assertEqual(self.get("定轨" + first), "\n定轨已取消")
        self.assertEqual(self.read()["weapon"]["fate"], 0)
        self.assertEqual(self.read()["weapon"]["path"], -1)
        self.assertEqual(self.get("定轨清除"), f"定轨成功\n[√] {first}\n[  ] {second}")
        self.assertEqual(self.read()["draws"], 0)

    def test_pools_normal_quota_separate_quota_and_owner_bypass(self) -> None:
        role = self.get("十连2").values["data"]
        self.assertEqual(role["poolRole"], self.featured["up5_2"][0])
        self.assertEqual(len(role["list"]), 10)
        limit = self.get("武器十连", display_name="备用昵称", quota_name="")
        self.assertTrue(limit.startswith("\n"))
        weapon = self.get("武器十连", separate=True).values["data"]
        self.assertTrue(weapon["isWeapon"])
        self.assertEqual(weapon["bingWeapon"], self.featured["weapon5"][0])
        permanent = simulation.simulate(
            self.store, self.target, "武器常驻十连", True, 1
        ).values["data"]
        self.assertFalse(permanent["isWeapon"])
        self.assertEqual(permanent["poolName"], "常驻池")
        self.assertEqual(self.read()["draws"], 30)

    def test_command_acceptance(self) -> None:
        for cmd in (
            "十连",
            "###10连",
            "###定轨",
            "#定轨 取消定轨",
            "#定轨" + "甲" * 30,
        ):
            self.assertIsNotNone(re.fullmatch(simulation.PATTERN, cmd), cmd)
        for cmd in ("定轨1", "##定轨1", "#十一连", "#定轨\n武器"):
            self.assertIsNone(re.fullmatch(simulation.PATTERN, cmd), cmd)

    @unittest.skipUnless(
        os.environ.get("GENSHIN_REFERENCE"), "GENSHIN_REFERENCE is unset"
    )
    def test_pinned_rules_path_and_quota(self) -> None:
        commands = [
            "##武器常驻十连",
            "定轨1",
            "#定轨1",
            "#定轨 取消",
            "##定轨",
            "##定轨1",
        ]
        stars = [{"name": "物品甲", "num": 81}]
        quota = [
            dict(
                speaker="",
                master=False,
                type="weapon",
                separate=False,
                num=10,
                weaponNum=0,
                stars=[],
                week=0,
            ),
            dict(
                speaker="十字符的合成群名片",
                master=False,
                type="role",
                separate=False,
                num=10,
                weaponNum=0,
                stars=stars,
                week=2,
            ),
            dict(
                speaker="群名片",
                master=False,
                type="weapon",
                separate=True,
                num=10,
                weaponNum=0,
                stars=[],
                week=0,
            ),
            dict(
                speaker="群名片",
                master=True,
                type="role",
                separate=False,
                num=10,
                weaponNum=10,
                stars=[],
                week=0,
            ),
            dict(
                speaker="群名片",
                master=False,
                type="role",
                separate=True,
                num=10,
                weaponNum=10,
                stars=stars * 4,
                week=4,
            ),
        ]
        ref = Path(os.environ["GENSHIN_REFERENCE"]) / "apps" / "gacha.js"
        code = ref.read_text(encoding="utf-8")
        self.assertEqual(
            hashlib.sha256(code.encode()).hexdigest(),
            "4ad6c283b3efa257efc1b1f700e41d15f46d651ed0b6aec431dcb9e66968a329",
        )
        raw = subprocess.run(
            ["node", "--input-type=module", "-e", RUN_REFERENCE],
            input=json.dumps(
                dict(
                    code=code,
                    commands=commands,
                    weapons=self.featured["weapon5"],
                    quota=quota,
                )
            ),
            encoding="utf-8",
            capture_output=True,
            check=True,
            timeout=15,
            cwd=Path(__file__).resolve().parents[1],
        )
        result = json.loads(raw.stdout)
        self.assertEqual(
            result["match"],
            [bool(re.fullmatch(simulation.PATTERN, cmd)) for cmd in commands],
        )
        for (text, options), path, cmd in zip(
            result["replies"], result["pathResults"], ("定轨1", "定轨 取消", "定轨")
        ):
            self.assertEqual(self.get(cmd), text)
            self.assertEqual(options, {"at": "12345"})
            state = self.read()["weapon"]
            self.assertEqual(
                (state["path"] + 1, state["fate"]), (path["type"], path["fate"])
            )
        self.get("十连")
        strings = iter(result["replies"][len(result["pathResults"]) :])
        for case, blocked in zip(quota, result["quotaResults"], strict=True):
            state = self.read()
            state.update(
                draws=case["num"] + case["weaponNum"],
                weapon_draws=case["weaponNum"],
                stars=case["stars"],
                fives=case["week"],
            )
            with self.store.connection(True) as db:
                db.execute("UPDATE simulations SET data=?", (json.dumps(state),))
            cmd = "武器十连" if case["type"] == "weapon" else "十连"
            answer = simulation.simulate(
                self.store,
                self.target,
                cmd,
                case["master"],
                1,
                separate=case["separate"],
                quota_name=case["speaker"],
            )
            self.assertEqual(isinstance(answer, str), blocked)
            if blocked:
                text, options = next(strings)
                self.assertEqual(answer, text)
                self.assertEqual(options, {"recallMsg": 110})


RUN_REFERENCE = """
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { createRequire } from 'node:module'
const lodash = createRequire(path.resolve('engine/package.json'))('lodash')
const { code, commands, weapons, quota } = JSON.parse(fs.readFileSync(0, 'utf8'))
const user = {weapon: {type: 1, lifeNum: 2}}
const GachaData = {
  init: async () => ({NowPool: {weapon5: weapons}, user, saveUser() {}})
}
const isolated = {
  plugin: class { constructor(config) { this.rules = config.rule } },
  lodash,
  GachaData
}
vm.runInNewContext(code.replace(/^import .+$/gm, '')
  .replace('export class gacha', 'globalThis.Gacha = class gacha'), isolated)
const app = new isolated.Gacha()
const rules = app.rules.map(rule => new RegExp(rule.reg))
const replies = []
app.reply = (text, _, options) => replies.push([text, options])
app.e = {user_id: '12345'}
const pathResults = []
for (const msg of commands.filter(msg => rules[1].test(msg))) {
  app.e.msg = msg
  user.weapon.lifeNum = 2
  await app.weaponBing()
  pathResults.push({type: user.weapon.type, fate: user.weapon.lifeNum})
}
const quotaResults = quota.map(({speaker, master, type, separate, num, weaponNum, stars, week}) => {
  app.e = {sender: {card: speaker}, isMaster: master}
  app.GachaData = {
    type, set: {LimitSeparate: separate, count: 1, delMsg: 110},
    user: {today: {num, weaponNum, star: stars}, week: {num: week}}
  }
  return app.checkLimit()
})
process.stdout.write(JSON.stringify({
  match: commands.map(msg => rules.some(rule => rule.test(msg))),
  pathResults, quotaResults, replies
}))
"""
