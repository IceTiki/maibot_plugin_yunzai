"""Offline strategy collection and transport behavior."""

import asyncio
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image
from maibot_sdk.context import PluginContext, PluginPaths
from plugin import COMMANDS, create_plugin
from maibot_yunzai_services import strategy as sdk_strategy

from yunzai import strategy
from yunzai.legacy import import_settings
from yunzai.store import Store
from yunzai.transport import Target

IMAGE_URL = "https://upload-bbs.mihoyo.com/strategy-synthetic.jpg"
SOURCE4_POST = {
    "post": {
        "subject": "合成合集总帖",
        "structured_content": r"[{\"insert\":\"【刻晴】\"},{\"insert\":{\"image\":\"wanted\/{}\"}}]",
    },
    "image_list": [
        dict(
            image_id="cover", url="https://upload-bbs.mihoyo.com/cover.jpg", size="20"
        ),
        dict(image_id="wanted", url=IMAGE_URL, size="6"),
    ],
}

RUN_ORIGINAL = """
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import {createRequire} from 'node:module'
const require = createRequire(path.resolve('engine/package.json'))
const {code, posts} = JSON.parse(fs.readFileSync(0, 'utf8'))
const observed = {}
let config = "defaultSource: 1\\n"
const isolated = {
  plugin: class {},
  gsCfg: {
    cpCfg() {},
    getConfig() {return {defaultSource: Number(config.match(/defaultSource: (\\d)/)[1])}},
    getRole() {return {name: '刻晴', roleId: '10000042'}}
  },
  fs: {
    readFileSync() {return config},
    writeFileSync(_, value) {config = value},
    existsSync() {return false}
  },
  lodash: require('lodash'),
  segment: {button: () => null},
  logger: {mark() {}, error() {}},
  common: {downFile: async url => {observed.url = url; return true}}
}
vm.runInNewContext(code.replace(/^import .+$/gm, '')
  .replace('export class strategy', 'globalThis.Strategy = class strategy'), isolated)
const app = new isolated.Strategy()
app.e = {reply: message => {observed.reply = message}}
app.getData = async () => ({data: {posts}})
await app.getImg('刻晴', 4)
app.getData = async () => {throw Error('fixture unavailable')}
await app.getImg('刻晴', 4)
const management = {}
app.e.reply = message => {management.current = message}
await app.strategy_help()
management.help = management.current
app.e.msg = '#设置默认攻略'
await app.strategy_setting()
management.missing = management.current
app.e.msg = '设置默认攻略4'
await app.strategy_setting()
management.set = management.current
const fresh = new isolated.Strategy()
fresh.getImg = async (_, group) => {management.source = group; return false}
fresh.e = {msg: '刻晴攻略'}
await fresh.strategy()
fresh.e.msg = '#刻晴攻略7'
await fresh.strategy()
management.selected = management.source
fresh.e.msg = '刻晴攻略'
await fresh.strategy()
observed.management = management
delete management.current
process.stdout.write(JSON.stringify(observed))
"""


class StrategySelectionTests(unittest.TestCase):
    def test_source4_matches_cleaned_reference_id_and_ignores_cover_size(self) -> None:
        self.assertEqual(strategy.select_image("刻晴", 4, [SOURCE4_POST]), IMAGE_URL)
        self.assertEqual(strategy.select_image("琴", 4, [SOURCE4_POST]), "")

    @unittest.skipUnless(
        os.environ.get("GENSHIN_REFERENCE"), "GENSHIN_REFERENCE is unset"
    )
    def test_fixed_source4_oracle(self) -> None:
        path = Path(os.environ["GENSHIN_REFERENCE"]) / "apps" / "strategy.js"
        code = path.read_text(encoding="utf-8")
        self.assertEqual(
            hashlib.sha256(code.encode()).hexdigest(),
            "e902ce51eea8d2a2b6b20f99a40d70bc16ca393322e8e205d8ff88ee1fdb76b8",
        )
        result = subprocess.run(
            ["node", "--input-type=module", "-e", RUN_ORIGINAL],
            input=json.dumps({"code": code, "posts": [SOURCE4_POST]}),
            cwd=Path(__file__).resolve().parents[1],
            encoding="utf-8",
            capture_output=True,
            timeout=10,
            check=True,
        )
        self.assertEqual(
            json.loads(result.stdout),
            {
                "url": IMAGE_URL + strategy.OSS,
                "reply": "暂无攻略数据，请稍后再试",
                "management": {
                    "help": strategy.HELP,
                    "missing": strategy.SETTING_HELP,
                    "set": "默认攻略已设置为: 4",
                    "source": 4,
                    "selected": "7",
                },
            },
        )


class StrategyTransportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "fixture.sqlite")
        self.target = Target("qq", "90001", "12345", "", "", "")
        image = BytesIO()
        Image.new("RGB", (8, 9), "red").save(image, "JPEG")
        self.image = image.getvalue()

    async def test_claim_checks_role_aliases_without_fetching(self) -> None:
        self.store.alias("account:90001", "gs", "薄荷灯", "刻晴")
        with (
            patch.object(strategy, "api") as api,
            patch.object(strategy, "read_public") as images,
        ):
            for cmd in (
                "攻略说明",
                "设置默认攻略",
                "设置默认攻略7",
                "薄荷灯攻略4",
                "雷主攻略",
                "旅行者攻略2",
            ):
                self.assertTrue(strategy.accepts(self.store, self.target, cmd))
            for cmd in ("旅游攻略", "设置默认攻略8", "海瑟音攻略", "攻略内容"):
                self.assertFalse(strategy.accepts(self.store, self.target, cmd))
            self.assertEqual(
                await strategy.command(self.store, self.target, "旅行者攻略2"),
                "请选择：风主攻略2、岩主攻略2、雷主攻略2、草主攻略2、水主攻略2",
            )
        api.assert_not_called()
        images.assert_not_called()

    async def test_success_cache_and_failed_refresh(self) -> None:
        with (
            patch.object(
                strategy, "api", return_value={"posts": [SOURCE4_POST]}
            ) as api,
            patch.object(strategy, "read_public", return_value=self.image) as download,
        ):
            self.assertEqual(
                await strategy.command(self.store, self.target, "刻晴攻略4"), self.image
            )
            api.assert_called_once()
            self.assertEqual(api.call_args.kwargs["collection_id"], 341523)
            download.assert_called_once_with(IMAGE_URL + strategy.OSS, 16 * 1024 * 1024)
            download.side_effect = OSError("synthetic error")
            self.assertEqual(
                await strategy.command(self.store, self.target, "刻晴攻略4"), self.image
            )
            download.assert_called_once()
            self.assertEqual(
                await strategy.command(self.store, self.target, "更新刻晴攻略4"),
                self.image,
            )
            self.assertEqual(download.call_count, 2)

    async def test_missing_collection_and_download_are_distinct(self) -> None:
        with patch.object(strategy, "api", return_value={"posts": []}):
            result = await strategy.command(self.store, self.target, "刻晴攻略4")
            self.assertIn("暂无刻晴攻略（OH是姜姜呀）", result)
        with patch.object(strategy, "api", side_effect=OSError("synthetic error")):
            result = await strategy.command(self.store, self.target, "刻晴攻略4")
            self.assertEqual(result, "暂无攻略数据，请稍后再试")
        with (
            patch.object(strategy, "api", return_value={"posts": [SOURCE4_POST]}),
            patch.object(strategy, "read_public", return_value=b"not an image"),
        ):
            result = await strategy.command(self.store, self.target, "刻晴攻略4")
            self.assertEqual(result, "攻略图片暂不可用，请稍后再试")


class StrategySdkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.plugin = await self.open_plugin()

    async def open_plugin(self):
        plugin = create_plugin()
        plugin.set_plugin_config(
            {"plugin": {"enabled": True, "config_version": "0.1.0"}}
        )
        context = PluginContext("tiki.yunzai", paths=PluginPaths(self.path, self.path))
        context.api.call = AsyncMock(return_value={"retcode": 0})
        plugin._set_context(context)
        await plugin.on_load()
        self.addAsyncCleanup(plugin.on_unload)
        return plugin

    async def dispatch(
        self, text, *, user="90002", account="90001", group="", plugin=None
    ):
        plugin = plugin or self.plugin
        with patch.object(plugin, "deliver", new=AsyncMock()) as send:
            result = await plugin.community_command(
                text=text,
                group_id=group,
                user_id=user,
                platform="qq",
                stream_id="synthetic",
                message={
                    "account_id": account,
                    "raw_message": {"type": "text", "data": text},
                },
            )
            if plugin.inbox_tasks:
                await asyncio.gather(*plugin.inbox_tasks.values())
            return result, send.await_args.args[1] if send.await_count else None

    async def test_native_default_and_override_persist_across_senders_and_restart(self):
        for command in ("攻略说明", "#设置默认攻略", "设置默认攻略4", "#刻晴攻略7"):
            self.assertIsNotNone(re.fullmatch(COMMANDS["community"], command))
        self.assertIsNone(re.fullmatch(COMMANDS["community"], "#设置默认攻略8"))
        self.assertEqual((await self.dispatch("攻略说明"))[1], strategy.HELP)
        self.assertEqual(
            (await self.dispatch("#设置默认攻略"))[1], strategy.SETTING_HELP
        )
        self.assertEqual(
            (await self.dispatch("设置默认攻略4", group="81001"))[1],
            "默认攻略已设置为: 4",
        )
        with patch.object(sdk_strategy, "api", return_value={"posts": []}) as api:
            await self.dispatch("#刻晴攻略7", user="90003")
            self.assertEqual(api.call_args.kwargs["collection_id"], 1812949)
            await self.dispatch("#刻晴攻略", user="90003")
            self.assertEqual(api.call_args.kwargs["collection_id"], 341523)
            fresh = await self.open_plugin()
            await self.dispatch("#刻晴攻略", user="90004", plugin=fresh)
            self.assertEqual(api.call_args.kwargs["collection_id"], 341523)
            api.reset_mock()
            await self.dispatch("#刻晴攻略", account="90008", plugin=fresh)
            self.assertCountEqual(
                [call.kwargs["collection_id"] for call in api.call_args_list],
                strategy.COLLECTIONS[0],
            )
        self.assertEqual(
            (await self.dispatch("#设置默认攻略", plugin=fresh))[1],
            strategy.SETTING_HELP,
        )
        with self.plugin.game.store.connection() as db:
            rows = db.execute("SELECT account,source FROM strategy_source").fetchall()
        self.assertEqual(rows, [("90001", 4)])

    async def test_sdk_uses_imported_default_and_keeps_local_update(self) -> None:
        snapshot = self.path / "legacy"
        write_legacy_source(snapshot, "defaultSource: 4", "defaultSource: 1")
        count = "默认攻略来源新增"
        store = self.plugin.game.store
        self.assertEqual(import_settings(store, "90001", snapshot)[count], 1)
        with patch.object(sdk_strategy, "api", return_value={"posts": []}) as api:
            await self.dispatch("#刻晴攻略", user="90003")
            self.assertEqual(api.call_args.kwargs["collection_id"], 341523)
            await self.dispatch("#设置默认攻略7", user="90002")
            self.assertEqual(import_settings(store, "90001", snapshot)[count], 0)
            await self.dispatch("#刻晴攻略", user="90004")
            self.assertEqual(api.call_args.kwargs["collection_id"], 1812949)

    async def test_group_feature_rule_blocks_default_setting(self):
        with patch.object(
            self.plugin, "group_options", return_value={"disable": ["米游社攻略"]}
        ):
            result, message = await self.dispatch("#设置默认攻略6", group="81001")
        self.assertFalse(result[0])
        self.assertIsNone(message)


def write_legacy_source(root: Path, override: str | None, default: str | None) -> None:
    for kind, yaml in (
        ("config/mys.set.yaml", override),
        ("defSet/mys/set.yaml", default),
    ):
        if yaml is None:
            continue
        path = root / "plugins" / "genshin" / kind
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml, encoding="utf-8")


class LegacyStrategySourceTests(unittest.TestCase):
    def test_missing_invalid_default_and_secondary_import(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory)
            snapshot = path / "legacy"
            store = Store(path / "game.sqlite")
            count = "默认攻略来源新增"
            self.assertEqual(import_settings(store, "no-files", snapshot)[count], 0)
            write_legacy_source(snapshot, "defaultSource: true", "defaultSource: 8")
            self.assertEqual(import_settings(store, "bad-values", snapshot)[count], 0)
            write_legacy_source(snapshot, "cookieDoc: test", "defaultSource: 1")
            self.assertEqual(
                import_settings(store, "upstream-default", snapshot)[count], 1
            )
            write_legacy_source(snapshot, "defaultSource: '4'", "defaultSource: 2")
            self.assertEqual(import_settings(store, "override", snapshot)[count], 1)
            write_legacy_source(snapshot, "defaultSource: [", "defaultSource: 3")
            self.assertEqual(import_settings(store, "malformed", snapshot)[count], 1)
            self.assertEqual(import_settings(store, "override", snapshot)[count], 0)
            with store.connection() as db:
                rows = db.execute(
                    "SELECT account,source FROM strategy_source ORDER BY account"
                ).fetchall()
            self.assertEqual(
                rows, [("malformed", 3), ("override", 4), ("upstream-default", 1)]
            )
