import asyncio
from datetime import datetime
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

from maibot_sdk.context import PluginContext, PluginPaths
from plugin import Target as PluginTarget, create_plugin, diary as plugin_diary
from yunzai import diary
from yunzai.store import Store


def sample(game: str, current: int, other: int) -> dict:
    first, second = diary.keys(game)
    return {
        "month_data": {
            "current_" + first: current,
            "last_" + first: 12345,
            "current_" + second: other,
            "last_" + second: 100,
            "group_by": [],
        }
    }


class DiaryViewsTests(unittest.TestCase):
    def test_native_query_acceptance(self) -> None:
        for text, response in (
            ("原石", None),
            ("#原石", ("gs", "原石")),
            ("札记十月", ("gs", "札记十月")),
            ("札记00000002月月", ("gs", "札记00000002月月")),
            ("##星铁星琼二月", ("sr", "星琼二月")),
            ("#去年星铁星琼统计", ("sr", "去年星琼统计")),
            ("2023年原石统计", ("gs", "2023年原石统计")),
        ):
            with self.subTest(text=text):
                self.assertEqual(diary.query_command(text), response)
                if response:
                    self.assertIsNotNone(re.fullmatch(diary.PATTERN, response[1]))

    def test_monthly_view_formats_currency_and_template_dates(self) -> None:
        now = datetime(2026, 1, 9, tzinfo=diary.CN)
        for game in ("gs", "sr"):
            with self.subTest(game=game):
                original = sample(game, 12080, 30000)
                view = diary.month_view(original, game, "123456789", 1, now)
                self.assertEqual(view.mode, "ledger")
                data = view.values["data"]
                self.assertEqual(data["day"], "1月9号")
                self.assertEqual(data["nowDay"], "2026年01月09日")
                counts = data["month_data"]
                first, second = diary.keys(game)
                self.assertEqual(counts["current_" + first], "1.21 w")
                self.assertEqual(counts["last_" + first], "1.23 w")
                self.assertEqual(counts["gacha"], "76")
                self.assertEqual(counts["current_" + second], "3.0 w")
                self.assertEqual(original["month_data"]["current_" + second], 30000)


REFERENCE_LEDGER_SHA256 = (
    "283bd773547555c8c968cf3120ae541216954f6269887e20176b5989e7f811c7"
)
REFERENCE_ROOT = Path(__file__).resolve().parents[1]

RUN_LEDGER_REFERENCE = """
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { createRequire } from 'node:module'
const require = createRequire(path.resolve('engine/package.json'))
const moment = require('moment')
const lodash = require('lodash')
const {code, timestamp, cases} = JSON.parse(fs.readFileSync(0, 'utf8'))
moment.now = () => timestamp

const output = []
for (const {text, game, data} of cases) {
  let apiMonth
  const isolated = {
    base: class {},
    moment,
    lodash,
    Date: class extends Date { constructor() { super(timestamp) } },
    MysInfo: {async get(_event, _endpoint, {month}) {
      apiMonth = month
      return {retcode: 0, data}
    }},
    Character: {get: () => ({imgs: {face: ''}})}
  }
  vm.runInNewContext(code.replace(/^import .+$/gm, '')
    .replace('export default class Ledger', 'globalThis.Ledger = class Ledger'),
    isolated)
  const ledger = new isolated.Ledger({msg: text, isSr: game === 'sr'})
  ledger.saveLedger = () => {}
  const {day, nowDay, srday, month_data} = await ledger.get()
  output.push({apiMonth: Number(apiMonth), day, nowDay, srday, month_data})
}
process.stdout.write(JSON.stringify(output))
"""


@unittest.skipUnless(os.environ.get("GENSHIN_REFERENCE"), "GENSHIN_REFERENCE is unset")
class DiaryOriginalOracleTests(unittest.TestCase):
    def test_monthly_fields_and_api_month_follow_fixed_model(self) -> None:
        now = datetime(2026, 6, 9, tzinfo=diary.CN)
        inputs = (("gs", "#原石6月", 6), ("sr", "##星琼5月", 5), ("sr", "星琼六月", 6))
        cases = []
        for game, text, _ in inputs:
            data = sample(game, 11250, 12500)
            data["day_data"] = {}
            cases.append({"text": text, "game": game, "data": data})
        ref = Path(os.environ["GENSHIN_REFERENCE"]) / "model" / "ledger.js"
        code = ref.read_text(encoding="utf-8")
        self.assertEqual(
            hashlib.sha256(code.encode()).hexdigest(), REFERENCE_LEDGER_SHA256
        )
        output = subprocess.run(
            ["node", "--input-type=module", "-e", RUN_LEDGER_REFERENCE],
            input=json.dumps(
                dict(code=code, timestamp=int(now.timestamp() * 1000), cases=cases)
            ),
            encoding="utf-8",
            capture_output=True,
            cwd=REFERENCE_ROOT,
            env={**os.environ, "TZ": "Asia/Shanghai"},
            check=True,
            timeout=30,
        )
        original = json.loads(output.stdout)
        for i, (game, text, month) in enumerate(inputs):
            with self.subTest(game=game, text=text):
                expected = original[i]
                self.assertEqual(
                    expected.pop("apiMonth"), month if game == "gs" else 202600 + month
                )
                actual = diary.month_view(
                    cases[i]["data"], game, "123456789", month, now
                )
                self.assertEqual(
                    {key: actual.values["data"][key] for key in expected}, expected
                )


class DiaryReportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.store = Store(Path(workspace.name) / "diary.sqlite")
        diary.schema(self.store)
        self.uid = "123456789"
        self.now = datetime(2026, 1, 9, tzinfo=diary.CN)
        self.vault = Mock(store=self.store)
        self.vault.client.return_value.default_game = "sr"
        self.vault.client.return_value.request_ledger = AsyncMock()
        clock = patch.object(diary, "datetime", wraps=datetime)
        self.addCleanup(clock.stop)
        clock.start().now.return_value = self.now

    async def test_explicit_year_is_local_and_partitioned(self) -> None:
        diary.save(
            self.store, "fixture", "sr", self.uid, 2025, 12, sample("sr", 880, 3)
        )
        diary.save(self.store, "other", "sr", self.uid, 2026, 1, sample("sr", 999, 9))
        history = await diary.report(
            self.vault, "owner", "fixture", "sr", self.uid, "去年星铁星琼统计"
        )
        self.assertEqual(history.values["data"]["yearText"], "2025年-")
        self.assertEqual(history.values["data"]["allGacha"], 9)
        self.assertEqual(
            history.values["data"]["primogemsMonth"],
            [{"value": 880, "year": "2025", "month": "12", "name": "星琼"}],
        )
        self.vault.credential.assert_called_once_with("owner", "sr", self.uid)
        for command in ("今年星琼统计", "2024年星琼统计"):
            value = await diary.report(
                self.vault, "owner", "fixture", "sr", self.uid, command
            )
            self.assertIn("无星琼统计数据", value)
        self.vault.client.assert_not_called()

    async def test_month_end_refreshes_provisional_rows_once_and_keeps_final_total(
        self,
    ):
        # Older development versions and imported current-month snapshots lack isUpdate.
        provisional = sample("sr", 320, 2)
        diary.save(self.store, "fixture", "sr", self.uid, 2025, 12, provisional)
        client = self.vault.client.return_value
        client.request_ledger.side_effect = [
            OSError("unavailable"),
            sample("sr", 960, 4),
        ]
        args = self.vault, "owner", "fixture", "sr", self.uid, [(2025, 12)], self.now
        with self.assertRaises(OSError):
            await diary.refresh(*args)
        self.assertEqual(
            diary.cached_months(self.store, "fixture", "sr", self.uid)[2025, 12],
            provisional,
        )
        await diary.refresh(*args)
        # A slower December request cannot replace the final total in January.
        diary.save(self.store, "fixture", "sr", self.uid, 2025, 12, provisional)
        row = (await diary.refresh(*args))[2025, 12]
        self.assertIs(row["isUpdate"], True)
        self.assertEqual(row["month_data"]["current_hcoin"], 960)
        self.assertEqual(client.request_ledger.await_count, 2)

    async def test_rolling_report_keeps_latest_tie_but_charts_chronologically(
        self,
    ) -> None:
        client = self.vault.client.return_value
        client.request_ledger.return_value = sample("sr", 160, 2)
        view = await diary.report(
            self.vault, "owner", "fixture", "sr", self.uid, "星琼统计"
        )
        data = view.values["data"]
        self.assertEqual(data["maxPrimogems"]["month"], "1")
        self.assertEqual(
            [(row["year"], row["month"]) for row in data["primogemsMonth"]],
            [("2025", "11"), ("2025", "12"), ("2026", "1")],
        )
        self.assertEqual(
            [call.kwargs["month"] for call in client.request_ledger.await_args_list],
            [202601, 202512, 202511],
        )


class DiaryBackfillTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        path = Path(workspace.name)
        self.plugin = create_plugin()
        self.plugin.set_plugin_config(
            {"plugin": {"enabled": True, "config_version": "0.1.0"}}
        )
        context = PluginContext("tiki.yunzai", paths=PluginPaths(path, path))
        context.api.call = AsyncMock(return_value={"retcode": 0})
        self.plugin._set_context(context)
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)

        self.event = {
            "platform": "qq",
            "user_id": "12345",
            "message": {"account_id": "90001"},
        }
        self.target = PluginTarget.read(self.event)
        self.uid = "123456789"
        self.plugin.game.store.bind(self.target.owner, "sr", self.uid)
        self.now = datetime(2026, 1, 9, tzinfo=diary.CN)
        clock = patch.object(plugin_diary, "datetime", wraps=datetime)
        self.addCleanup(clock.stop)
        clock.start().now.return_value = self.now
        sender = patch.object(self.plugin, "deliver", new=AsyncMock())
        self.addCleanup(sender.stop)
        self.deliver = sender.start()

    async def query(self) -> None:
        await asyncio.wait_for(
            self.plugin.account_command(text="#星琼", **self.event), 2
        )
        await asyncio.wait_for(asyncio.gather(*self.plugin.inbox_tasks.values()), 2)

    async def pending(self) -> None:
        await asyncio.wait_for(asyncio.gather(*self.plugin.archive_jobs.values()), 2)

    async def test_monthly_reply_precedes_backfill_and_worker_is_deduplicated(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def ledger(uid, *, game, month):
            if month == 202512:
                started.set()
                await release.wait()
            return sample("sr", 160, 1)

        endpoint = AsyncMock(side_effect=ledger)
        client = Mock(default_game="sr", request_ledger=endpoint)
        with patch.object(self.plugin.game.vault, "client", return_value=client):
            await self.query()
            await asyncio.wait_for(started.wait(), 2)
            self.assertEqual(self.deliver.await_count, 1)
            self.assertEqual(self.deliver.await_args.args[1].mode, "ledger")
            self.assertEqual(len(self.plugin.archive_jobs), 1)
            existing = next(iter(self.plugin.archive_jobs.values()))
            self.plugin.queue_diary_backfill(
                self.target.owner,
                self.target.account,
                "sr",
                self.uid,
                [(2025, 12), (2025, 11)],
                self.now,
            )
            self.assertEqual(list(self.plugin.archive_jobs.values()), [existing])
            self.assertFalse(existing.done())
            release.set()
            await self.pending()
        self.assertEqual(
            [call.kwargs["month"] for call in endpoint.await_args_list],
            [202601, 202512, 202511],
        )
        self.assertEqual(self.deliver.await_count, 1)

    async def test_failed_backfill_can_retry_only_unfinished_months(self):
        attempts = []

        async def ledger(uid, *, game, month):
            attempts.append(month)
            if month == 202511 and attempts.count(month) == 1:
                raise OSError("synthetic failure")
            return sample("sr", 160, 1)

        client = Mock(default_game="sr", request_ledger=AsyncMock(side_effect=ledger))
        with patch.object(self.plugin.game.vault, "client", return_value=client):
            await self.query()
            await self.pending()
            self.assertFalse(self.plugin.archive_jobs)
            self.assertEqual(self.deliver.await_count, 1)
            await self.query()
            await self.pending()
        self.assertEqual(attempts, [202601, 202512, 202511, 202601, 202511])
        self.assertEqual(self.deliver.await_count, 2)
        self.assertEqual(
            [call.args[1].mode for call in self.deliver.await_args_list],
            ["ledger", "ledger"],
        )
