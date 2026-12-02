"""Offline tests for the public wish feed and QQ update lifecycle."""

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from maibot_sdk.context import PluginContext, PluginPaths

import plugin
from maibot_yunzai_services import gacha_link as sdk_link
from maibot_yunzai_services.transport import Target
from yunzai import gacha_link
from yunzai.store import Store


UID = "123456789"
OTHER_UID = "123456780"
PRIVATE_LINK = (
    "https://webstatic.mihoyo.com/index.html?authkey=synthetic-fixture&game_biz=hk4e_cn"
)


def record(record_id, pool, uid=UID, name="合成物品"):
    return {
        "id": str(record_id),
        "uid": uid,
        "name": name,
        "time": "2026-01-01 00:00:00",
        "gacha_type": str(pool),
        "rank_type": "5",
    }


def archive(records):
    return json.dumps({"info": {"uid": UID}, "list": records}).encode()


class FetchWishPagesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / "game.sqlite")

    async def test_incremental_uses_the_first_known_id_of_its_own_pool(self):
        self.store.import_records(
            "owner", "gs", archive([record(90, 302), record(70, 301), record(50, 100)])
        )
        link = gacha_link.parse_link(PRIVATE_LINK)
        page = [
            record(91, 301),
            record(90, 301),
            record(80, 301),
            record(70, 301),
            record(60, 301),
        ]
        cursors = []

        def feed(_, pool, cursor, *, page=1):
            cursors.append((pool, cursor, page))
            if pool == 301:
                return first_page
            return []

        first_page = page
        with patch.object(gacha_link, "read_page", side_effect=feed):
            uid, result = await gacha_link.sync_records(
                self.store, "owner", link, False
            )
        self.assertEqual(uid, UID)
        self.assertEqual(
            cursors, [(301, "0", 1), (302, "0", 1), (500, "0", 1), (200, "0", 1)]
        )
        self.assertIn("[角色]记录获取成功，更新3条", result)
        stored = {
            row["id"]: row["gacha_type"]
            for row in self.store.records("owner", "gs", UID)
        }
        self.assertEqual(
            stored, {"50": "100", "70": "301", "80": "301", "90": "302", "91": "301"}
        )

    async def test_full_refresh_checks_short_pages_in_both_games_and_keeps_old_pool(
        self,
    ):
        self.store.import_records(
            "owner", "gs", archive([record(50, 100), record(70, 301, name="旧名")])
        )
        for game, pools in (
            ("gs", (301, 302, 500, 200)),
            ("sr", (11, 12, 21, 22, 1, 2)),
        ):
            with self.subTest(game=game):
                link = gacha_link.WishLink(game, False, "synthetic-fixture")
                first = pools[0]
                calls = []

                def feed(_, pool, cursor, *, page=1):
                    calls.append((pool, cursor, page))
                    if pool != first:
                        return []
                    return {
                        1: [record(70, pool, name="核对新名")],
                        2: [record(50, pool), record(40, pool)],
                    }.get(page, [])

                with patch.object(gacha_link, "read_page", side_effect=feed):
                    _, result = await gacha_link.sync_records(
                        self.store, "owner", link, True
                    )
                self.assertEqual(
                    calls[:3], [(first, "0", 1), (first, "70", 2), (first, "40", 3)]
                )
                self.assertEqual([p for p, _, _ in calls[3:]], list(pools[1:]))
                rows = {r["id"]: r for r in self.store.records("owner", game, UID)}
                self.assertEqual(rows["70"]["name"], "核对新名")
                self.assertEqual(
                    rows["50"]["gacha_type"], "100" if game == "gs" else "11"
                )
                self.assertEqual(rows["40"]["gacha_type"], str(first))
                if game == "gs":
                    self.assertIn("保留 1 条与旧池 ID 冲突的本地记录", result)
                else:
                    self.assertIn("【*光锥记录】", result)

    async def test_pool_failure_never_reports_completion_or_writes_partial_data(self):
        link = gacha_link.parse_link(PRIVATE_LINK)
        initial = [record(10, 100)]
        self.store.import_records("owner", "gs", archive(initial))
        progress = AsyncMock()

        def fail(_, pool, cursor, *, page=1):
            if pool == 302:
                raise ValueError("synthetic later-pool failure")
            return [record(70, pool)] if pool == 301 and page == 1 else []

        with patch.object(gacha_link, "read_page", side_effect=fail):
            with self.assertRaisesRegex(ValueError, "synthetic later-pool failure"):
                await gacha_link.sync_records(
                    self.store, "owner", link, True, on_start=progress
                )
        self.assertEqual(
            [row["id"] for row in self.store.records("owner", "gs", UID)], ["10"]
        )
        progress.assert_awaited_once()
        with patch.object(
            gacha_link,
            "read_page",
            side_effect=lambda _, pool, cursor, *, page=1: (
                [record(70, pool)] if pool == 301 and page == 1 else []
            ),
        ):
            uid, result = await gacha_link.sync_records(self.store, "owner", link, True)
        self.assertEqual(uid, UID)
        self.assertIn("新增 1 条", result)
        self.assertEqual(
            [row["id"] for row in self.store.records("owner", "gs", UID)], ["10", "70"]
        )


class FetchWishQQTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name)
        self.app = plugin.create_plugin()
        self.app.set_plugin_config(
            {"plugin": {"enabled": True, "config_version": "0.1.0"}}
        )
        ctx = PluginContext("tiki.yunzai", paths=PluginPaths(path, path))
        ctx.api.call = AsyncMock(return_value={"retcode": 0})
        self.app._set_context(ctx)
        await self.app.on_load()
        self.addAsyncCleanup(self.app.on_unload)
        self.deliver = AsyncMock()
        self.app.deliver = self.deliver
        self.target = Target.read(self.event(""))

    @staticmethod
    def event(text, group=""):
        return {
            "platform": "qq",
            "user_id": "90002",
            "group_id": group,
            "stream_id": "synthetic",
            "message": {
                "account_id": "90001",
                "raw_message": {"type": "text", "data": text},
            },
        }

    async def test_private_full_request_is_one_shot_and_retriable_with_the_actual_link_uid(
        self,
    ):
        command = "设置全量更新祈愿记录"
        self.assertIsNotNone(re.fullmatch(plugin.COMMANDS["history"], command))
        await self.app.history_command(text=command, **self.event(command))
        await asyncio.gather(*self.app.inbox_tasks.values())
        self.assertIn("10分钟内", self.deliver.await_args.args[1])
        self.app.game.store.bind(self.target.owner, "gs", OTHER_UID)

        started, release = asyncio.Event(), asyncio.Event()
        attempt = 0

        async def fetch(store, owner, link, full, *, on_start):
            nonlocal attempt
            attempt += 1
            self.assertTrue(full)
            self.assertEqual(owner, self.target.owner)
            self.assertNotIn("synthetic-fixture", repr(link))
            await on_start()
            if attempt == 1:
                started.set()
                await release.wait()
                raise TimeoutError()
            return UID, "抽卡完成"

        picture = plugin.MiaoView("recordLog", {})
        with (
            patch.object(sdk_link, "sync_records", side_effect=fetch) as upstream,
            patch.object(self.app.game, "history", return_value=picture) as history,
        ):
            self.assertEqual(
                await self.app.followup(**self.event(PRIVATE_LINK)), {"action": "abort"}
            )
            original = self.app.gacha_jobs[self.target.owner]
            await asyncio.wait_for(started.wait(), 1)
            self.assertEqual(
                await self.app.followup(**self.event(PRIVATE_LINK)), {"action": "abort"}
            )
            self.assertIs(self.app.gacha_jobs[self.target.owner], original)
            await asyncio.gather(*self.app.inbox_tasks.values())
            self.assertIn("正在更新", self.deliver.await_args.args[1])
            release.set()
            await original
            self.assertIn("失败", self.deliver.await_args.args[1])
            self.assertIn(self.target.owner, self.app.game.full_history)
            self.assertNotIn(self.target.owner, self.app.gacha_jobs)
            self.assertEqual(
                await self.app.followup(**self.event(PRIVATE_LINK)), {"action": "abort"}
            )
            await self.app.gacha_jobs[self.target.owner]
            self.assertEqual(upstream.await_count, 2)
            history.assert_called_once_with(
                self.target, "gs", "角色记录", imported_uid=UID
            )
        self.assertNotIn(self.target.owner, self.app.game.full_history)
        self.assertEqual(
            self.app.game.store.bindings(self.target.owner, "gs"), [OTHER_UID]
        )
        self.assertEqual(
            [call.args[1] for call in self.deliver.await_args_list[-3:]],
            ["抽卡完成", "已关闭全量更新抽卡记录", picture],
        )

    async def test_cancelled_fetch_releases_guard_without_consuming_full_mode(self):
        self.app.game.full_history[self.target.owner] = (
            asyncio.get_running_loop().time() + 600
        )
        started = asyncio.Event()

        async def paused(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        with patch.object(sdk_link, "sync_records", side_effect=paused):
            self.assertEqual(
                await self.app.followup(**self.event(PRIVATE_LINK)), {"action": "abort"}
            )
            job = self.app.gacha_jobs[self.target.owner]
            await asyncio.wait_for(started.wait(), 1)
            job.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await job
        self.assertNotIn(self.target.owner, self.app.gacha_jobs)
        self.assertIn(self.target.owner, self.app.game.full_history)
        self.deliver.assert_not_awaited()

    async def test_group_link_is_never_run(self):
        with patch.object(sdk_link, "sync_records", new=AsyncMock()) as upstream:
            self.assertEqual(
                await self.app.followup(**self.event(PRIVATE_LINK, group="81001")),
                {"action": "abort"},
            )
            await asyncio.gather(*self.app.inbox_tasks.values())
            upstream.assert_not_awaited()
        self.assertIn("撤回", self.deliver.await_args.args[1])


OLD_FETCH = r"""
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import {createRequire} from 'node:module'
const input=JSON.parse(fs.readFileSync(0,'utf8'))
const lodash=createRequire(path.resolve('engine/package.json'))('lodash')
const scope={
  process,path,fs:{existsSync:()=>false},lodash,
  base:class{constructor(e){this.e=e}},
  common:{sleep:async()=>{}},
  logger:{mark(){}},
}
vm.runInNewContext(input.source.replace(/^import .+$/gm,'')
.replace('const poolDetail = fs.existsSync(poolFile)','const poolDetail = false')
.replace('  ? (await import(pathToFileURL(poolFile).href)).poolDetail','  ? []')
.replace('export default class GachaLog','globalThis.GachaLog = class GachaLog'),scope)
const cases=[]
for (const game of ['gs','sr']) {
  const calls=[]
  const log=new scope.GachaLog({isSr:game==='sr'})
  log.type=log.pool[0].type
  log.getServer=()=>game==='sr'?'prod_gf_cn':'cn_gf01'
  log.logApi=async args=>{
    calls.push({pool:args.gacha_type,page:args.page,cursor:String(args.end_id)})
    return {retcode:0,data:{list:(args.page===1?[91,80]:args.page===2?[70,60]:[]).map(id=>({id:String(id)}))}}
  }
  const known=new Map([['70',true]])
  const update=await log.getAllLog(known,'synthetic')
  const incremental=calls.splice(0)
  log.fetchFullLog=true
  const full=await log.getAllLog(known,'synthetic')
  cases.push({game,pools:log.pool.map(pool=>pool.type),incremental,update,all:calls,full})
}
process.stdout.write(JSON.stringify(cases),()=>process.exit(0))
"""


@unittest.skipUnless(os.environ.get("GENSHIN_REFERENCE"), "GENSHIN_REFERENCE is unset")
class FixedFetchOracleTests(unittest.TestCase):
    def test_old_model_pool_order_short_pages_and_first_known_boundary(self):
        root = Path(plugin.create_plugin.__code__.co_filename).resolve().parent
        model = Path(os.environ["GENSHIN_REFERENCE"]) / "model" / "gachaLog.js"
        response = subprocess.run(
            ["node", "--input-type=module", "-e", OLD_FETCH],
            input=json.dumps({"source": model.read_text(encoding="utf8")}),
            cwd=root,
            timeout=15,
            capture_output=True,
            encoding="utf8",
        )
        self.assertEqual(response.returncode, 0, response.stderr)
        for observed in json.loads(response.stdout):
            with self.subTest(game=observed["game"]):
                pools = gacha_link.POOLS[observed["game"]]
                self.assertEqual(observed["pools"], list(pools))
                self.assertEqual(
                    [r["id"] for r in observed["update"]["list"]], ["91", "80"]
                )
                self.assertEqual(
                    [r["id"] for r in observed["full"]["list"]],
                    ["91", "80", "70", "60"],
                )
                self.assertEqual(
                    [r["cursor"] for r in observed["incremental"]], ["0", "80"]
                )
                self.assertEqual(
                    [r["cursor"] for r in observed["all"]], ["0", "80", "60"]
                )
