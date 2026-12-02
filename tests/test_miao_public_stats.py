"""Focused parity for Miao public statistics and owned team recommendations."""

import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from yunzai import abyss_stats as stats
from yunzai.store import Store
from yunzai.transport import Target


class StatsCacheTests(unittest.TestCase):
    def test_corrupt_cache_can_recover_and_valid_stale_cache_is_reused(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            cache = directory / "cons.json"
            cache.write_text("broken", encoding="utf8")
            payload = {"result": [{"role": "刻晴", "role_sum": 5}]}
            response = MagicMock()
            response.__enter__.return_value.read.return_value = (
                "callback(" + json.dumps(payload) + ");"
            ).encode()
            opener = Mock()
            opener.open.return_value = response
            with patch.object(stats, "build_opener", return_value=opener):
                self.assertEqual(stats.get(directory, "cons"), payload)
                self.assertEqual(stats.get(directory, "cons"), payload)
                opener.open.assert_called_once()
                older = time.time() - 3601
                os.utime(cache, (older, older))
                opener.open.side_effect = OSError("offline")
                self.assertEqual(stats.get(directory, "cons"), payload)
                older = time.time() - 86401
                os.utime(cache, (older, older))
                with self.assertRaisesRegex(ValueError, "统计数据获取失败"):
                    stats.get(directory, "cons")

    def test_usage_sources_and_registration(self):
        for cmd in (
            "角色持有率",
            "喵喵角色五命统计",
            "深渊12层出场率",
            "幽境危战使用率",
            "深渊组队",
            "深渊配队",
            "深渊配对",
        ):
            self.assertIsNotNone(re.fullmatch(stats.PATTERN, cmd))
        self.assertIsNone(re.fullmatch(stats.PATTERN, "深渊12层"))


class StatsQueriesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / "game.sqlite")
        self.target = Target("qq", "90001", "90002", "81001", "", "")
        self.uid = "123456789"
        self.vault = Mock()
        self.vault.uids.return_value = [self.uid]
        self.service = SimpleNamespace(
            store=self.store,
            vault=self.vault,
            recent_roster=AsyncMock(),
            roster_locks={},
        )
        self.store.bind(self.target.owner, "gs", self.uid)

    async def test_team_refreshes_only_the_owned_roster_and_keeps_cached_skills(self):
        old = {
            "id": 10000042,
            "level": 60,
            "talent": {"a": 8, "e": 6, "q": 9},
            "_talent": time.time_ns() // 1_000_000,
        }
        self.store.save_avatars("gs", self.uid, {"10000042": old})
        fresh = {"id": 10000042, "level": 80, "talent": {"q": 10}}
        self.service.recent_roster.return_value = {"10000042": fresh}
        with patch.object(stats, "get", return_value={"result": [], "has_list": []}):
            answer = await stats.report(self.service, self.target, "深渊配队")
        self.vault.uids.assert_called_once_with(self.target.owner, "gs")
        self.vault.client.assert_not_called()
        self.service.recent_roster.assert_awaited_once_with(
            self.target, "gs", self.uid, 120
        )
        self.assertEqual(answer.mode, "communityTeam")
        self.assertEqual(
            answer.values["avatars"]["10000042"],
            {**old, "level": 80, "talent": {"a": 8, "e": 6, "q": 10}},
        )

    async def test_team_requests_missing_official_talents_once(self):
        self.service.recent_roster.return_value = {
            "10000042": {"id": 10000042, "level": 80},
        }
        endpoint = AsyncMock(
            return_value={
                "skill_list": [
                    {"id": index, "max_level": 10, "level_current": level}
                    for index, level in enumerate((7, 8, 9), 1)
                ]
            }
        )
        self.vault.client.return_value = SimpleNamespace(request_calculator=endpoint)
        with patch.object(stats, "get", return_value={"result": [], "has_list": []}):
            for _ in range(2):
                answer = await stats.report(self.service, self.target, "深渊配队")
                row = answer.values["avatars"]["10000042"]
                self.assertEqual(row["talent"], {"a": 7, "e": 8, "q": 9})
        self.vault.client.assert_called_once_with(self.target.owner, "gs", self.uid)
        endpoint.assert_awaited_once()
        self.assertEqual(endpoint.await_args.args[0], "sync/avatar/detail")
        self.assertEqual(endpoint.await_args.kwargs["params"]["avatar_id"], 10000042)

    async def test_missing_owned_cookie_does_not_touch_roster_or_stats(self):
        self.vault.uids.return_value = ["123456780"]
        with patch.object(stats, "get") as public:
            answer = await stats.report(self.service, self.target, "深渊组队")
        self.assertEqual(answer, "请绑定ck后再使用#深渊组队")
        self.service.recent_roster.assert_not_awaited()
        public.assert_not_called()

    async def test_specialized_provider_errors_and_modes(self):
        with patch.object(stats, "get", side_effect=ValueError("fixture")) as query:
            self.assertEqual(
                await stats.report(self.service, self.target, "深渊使用率"),
                "深渊使用率数据获取失败，请稍后重试~",
            )
            self.assertEqual(query.call_args.args[1], "abyss")
            self.assertEqual(
                await stats.report(self.service, self.target, "幽境出场率"),
                "幽境危战使用率数据获取失败，请稍后重试~",
            )
            self.assertEqual(query.call_args.args[1], "hard")
            self.assertEqual(
                await stats.report(self.service, self.target, "角色持有率"),
                "角色持有数据获取失败，请稍后重试~",
            )


OLD_STATS = r"""
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import assert from 'node:assert/strict'
import lodash from './engine/node_modules/lodash/lodash.js'
const raw = JSON.parse(fs.readFileSync(0,'utf8'))
for (const kind of ['character','weapon']) {
  await import('./engine/runtime/resources/meta-gs/'+kind+'/index.js')
}
const {Character, Avatar} = await import('./engine/runtime/models/index.js')
const current = await import('./engine/community-stats.mjs')
const scope = {
  Character, lodash,
  Data: {getCacheJSON:async ()=>null,setCacheJSON:async ()=>{}},
  fetch: async url => ({
    ok:true, text:async ()=>JSON.stringify(url.includes('RoleAvg') ? raw.avg : raw.abyss)
  }),
  Common:{render:async (_, data)=>data},
  MysApi:{init:async ()=>({uid:'123456789'})},
  Player:{create:()=>({
    refreshMysDetail:async()=>{}, refreshTalent:async()=>{},
    getAvatarData:()=>Object.values(raw.avatars).map(row=>new Avatar(row,'gs'))
  })}
}
const strip = source => source.replace(/^import .+$/gm,'')
vm.runInNewContext(strip(raw.api).replace('export default HutaoApi','globalThis.HutaoApi = HutaoApi'),scope)
vm.runInNewContext(strip(raw.stat).replaceAll('export async function ','async function '),scope)
vm.runInNewContext(strip(raw.team).replace('export async function ','async function '),scope)
const plain = data => JSON.parse(JSON.stringify(data))
const clean = view => {
  const result=plain(view)
  for (const char of result.chars || []) delete char.side
  return result
}
const e = {msg:'#角色五命统计', reply(){}}
const ownership = clean(current.ownership({cmd:e.msg,avg:raw.avg,abyss:raw.abyss}))
assert.deepEqual(ownership,clean(await scope.ConsStat(e)))
assert.equal(ownership.chars.filter(row=>row.name==='刻晴').length,1)
e.msg='#深渊十二层使用率'
const usage = current.usage({cmd:e.msg,abyss:raw.abyss})
assert.deepEqual(plain(usage),plain(await scope.AbyssPct(e)))
e.msg='#幽境危战使用率'
assert.deepEqual(plain(current.usage({cmd:e.msg,abyss:raw.abyss})),plain(await scope.AbyssPct(e)))
e.msg='#深渊配队'
const teams = current.teams(raw)
assert.deepEqual(plain(teams),plain(await scope.AbyssTeam(e)))
assert.equal(teams.teams[12].length,1)
assert.equal(teams.teams[12][0].count,15)
for (const team of teams.teams[12]) {
  assert.ok(team.up.teamArr.every(id=>!team.down.teamArr.includes(id)))
}
process.stdout.write('stats parity',()=>process.exit(0))
"""


@unittest.skipUnless(os.environ.get("MIAO_REFERENCE"), "MIAO_REFERENCE is unset")
class FixedMiaoStatsTests(unittest.TestCase):
    def test_fixed_views_match_on_canonical_ownership_usage_and_pairs(self):
        ref = Path(os.environ["MIAO_REFERENCE"]) / "apps" / "stat"
        root = Path(stats.__file__).resolve().parents[1]
        roles = (
            ("刻晴", 10000042),
            ("琴", 10000003),
            ("胡桃", 10000046),
            ("七七", 10000035),
            ("莫娜", 10000041),
            ("迪卢克", 10000016),
            ("甘雨", 10000037),
            ("钟离", 10000030),
        )
        avg = {
            "result": [
                {"role": "刻晴", "c5": 20, "role_sum": 90},
                {"role": "琴", "c5": 10, "role_sum": 70},
                {"role": "阿晴", "c5": 33, "role_sum": 80},
            ],
            "last_update": "synthetic",
        }
        team_data = [
            {
                "role": [{"avatar": str(i)} for i in ids],
                "up_use_num": upper,
                "down_use_num": lower,
            }
            for ids, upper, lower in (
                ((0, 1, 2, 3), 10, 0),
                ((3, 2, 0, 1), 5, 0),
                ((0, 1, 2, 4), 0, 100),
                ((4, 5, 6, 7), 0, 20),
            )
        ]
        abyss = {
            "has_list": [
                {"name": name, "avatar": str(index), "own_rate": 50}
                for index, (name, _) in enumerate(roles)
            ],
            "result": [
                [
                    {
                        "rank_name": "S",
                        "rank_class": "S",
                        "list": [
                            {"name": "刻晴", "use_rate": 80},
                            {"name": "琴", "use_rate": 25},
                        ],
                    }
                ],
                team_data,
            ],
            "top_own": 100,
            "last_update": "synthetic",
        }
        avatars = {
            str(id): {"id": id, "level": 80, "talent": {"a": 5, "e": 7, "q": 9}}
            for _, id in roles
        }
        payload = dict(
            avg=avg,
            abyss=abyss,
            avatars=avatars,
            api=(ref / "HutaoApi.js").read_text(encoding="utf8"),
            stat=(ref / "AbyssStat.js").read_text(encoding="utf8"),
            team=(ref / "AbyssTeam.js").read_text(encoding="utf8"),
        )
        result = subprocess.run(
            ["node", "--input-type=module", "-e", OLD_STATS],
            input=json.dumps(payload),
            encoding="utf-8",
            capture_output=True,
            timeout=20,
            cwd=root,
            env={**os.environ, "YUNZAI_MIAO_RESOURCES": str(root / "engine/visuals")},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "stats parity")
